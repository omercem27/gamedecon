# GameDecon for developers

An agent looks at the recording and writes what it found into `answers.json`. The code does not
interpret a recording; it reads, shows, measures, checks and writes.

```
recordings --read--> OUT/ocr.jsonl, run.json --look, text, track--> the agent --> answers.json
                                                                        ^              |
                                                                        +--- check <---+
                                                                                       |
                                          deconstruction.xlsx, clips, report <--build--+
```

**Why.** Until version 0.3 there was a second way: a rules file per game drove code that interpreted
every frame. Every new kind of game brought cases the code did not know, and a wrong result looked as
sure as a right one. An agent with nothing but the text and the frames was right more often, for fewer
tokens (371 of 374 answers against 356, for about half the tokens), so that way was removed; the git history has it. What the agent
still got wrong were places it had not looked at closely, such as an ad between the last move and the
win screen. Those can be found without knowing the game, and that is the job of `check`.

## The parts

| Part | Files in `gamedecon/` | Job |
|---|---|---|
| Contract | `docs/ANSWERS.md`, `answers.py` | the keys; reads the file into typed objects and reports all problems of shape at once |
| Reading | `reading.py`, `tools.py`, `swift/` | the text into OUT, in slices that can be interrupted; building and running the Swift tools |
| | `convert.py`, `peek.py` | an MP4 of a recording that macOS cannot open, with ffmpeg; one sheet before reading, to see the language |
| Read text | `data.py`, `numbers.py`, `stretch.py` | loading `ocr.jsonl`; numbers and clocks out of recognised text; what `--out`, `--from`, `--box` ... mean |
| Tools for the agent | `look.py`, `edges.py`, `textline.py`, `track.py` | contact sheets of a stretch, and counted grids over their frames; which frames show an edge; text changes; one number over time |
| Checking | `check.py` with `check_sums.py`, `check_levels.py`, `check_values.py`, `check_edges.py` | contradictions and unseen places as questions: what the answers say about each other; balances, moves and timers against the text; starts, ends and results against the text |
| | `signs.py`, `findings.py`, `compare.py` | what the text of a recording says about its own game (level label, counters, win texts); questions, their ids and commands; differences between two answers |
| Delivery | `deliver.py`, `economy.py`, `cycles.py`, `coverage.py`, `summary.py` | the answers as tries, rows, totals, cycles, open questions and headline numbers (the shapes are in `model.py`) |
| | `evidence.py`, `sheets.py`, `media.py` | frames, icons, contact sheets and clips, and the order in which everything is written |
| | `columns.py`, `report.py`, `workbook.py` | every table once, for the CSV files and the workbook; report, `summary.json`; the Excel file |
| Instructions | `AGENTS.md`, `.agents/skills/gamedecon/SKILL.md` (the same folder as `.claude/skills/gamedecon`, by a link, because agents look in different places) | how the agent works, in the order that needs the fewest pictures; the traps that caused wrong answers. No definitions: those are in `docs/ANSWERS.md` |

## The files in OUT

- `ocr.jsonl`: for every recording a header, one line per sampling instant (every 250 ms), and a `done`
  line. A line stands for the time until the next one, so the durations add up to the recording.
- `run.json`: which recordings and settings the folder was read with. `read` refuses to mix others in;
  settings of 0.2 and 0.3 that are gone count only when they were not at their default.
- `converted/`: the MP4 files made from recordings that macOS cannot open, and `converted.json`, which
  says from what. `ocr.jsonl` names the MP4, `run.json` the recording. `--fresh` keeps them.
- `looked.jsonl`: which moments and which part of the frame every `look` showed, so that `check` knows
  what nobody looked at.
- `boards_checked.json`: each grid as it was drawn, so that `check` knows which boards were not drawn
  since they were last changed.
- `evidence.json`: what every frame, icon and clip was made from, so that `build` makes only what is
  missing or outdated and deletes what is no longer used.

## Rules to keep

- **The code knows no game.** A question of `check` must make sense for any game. When a new game
  goes wrong, first ask which contradiction would have shown it, or which trap is missing in the
  skill; do not add code that recognises the game.
- **The agent never computes.** Totals, play times and shares come from the entries, in one place.
- **Nothing is silent.** `check` asks, the agent looks and corrects or settles with a reason, and
  the settled questions are listed in the workbook. What cannot be read or made is a coverage item.
- **Blank is not zero.** `deliver.py` writes 0 or FALSE only when the answers say so. "Earned 0"
  needs a money entry or a balance that stood still, a blocker FALSE needs a counted board.
- **What the answers mean is decided in `docs/ANSWERS.md`**, and `deliver.py` follows it: the time
  from a level's end to its result screen counts as result, a resumed ad adds time but no ad, a
  booster that lasts counts in every level it runs through and is one use, and a board without a
  grid still has its counts. Another game played inside a level that went on later keeps its own
  time, uses and money (`answers.interruptions`, `deliver.other_games`). What another currency gains
  within 5 s after a reset belongs to the cycle the reset closed (`cycles.py`).
- **A sum says what it rests on.** `CurrencyTotals.remarks` ("Not certain" in the report, a row in the
  Summary sheet) names an end balance that was added up instead of read, and the changes that are
  not sure.
- **A number uses a whole token.** `numbers.py` repairs "1,25O" to 1250 and never cuts it to 125;
  "12.5" without a suffix is no number rather than a guess.
- **Times are seconds everywhere**, also behind a recording's name: `v2:11.5` (`stretch.typed_moment`).
- **Personal text stays in.** `text` and `track` replace mail addresses (`stretch.without_addresses`);
  the workbook, the report and the questions quote nothing from the screen. Only `ocr.jsonl` and
  `frames.csv` hold it.
- **The columns stay.** The CSV files, `summary.json` and the workbook keep every column and key, also
  the few that are always empty or the same (`columns.py`): the owner's own sheets count on them.
- **`report.md` is short.** It lists open questions, unsure answers and unexplained time, and only
  counts the notes and settled questions, which stand in the Coverage sheet and `coverage.csv`.
- A new key goes into `docs/ANSWERS.md`, `answers.py` and the skill together.

Recipes for Excel that are not obvious stand at the top of `workbook.py`. Excel for Mac can refuse to
open linked clips it was not given access to, so `clips.html` links every clip as well.

## How it is proved

- `make test`: unit tests on synthetic text, without a video. `tests/test_privacy.py` puts a private
  sentence in every place of the screen and looks for it in every file that may be shared;
  `tests/test_outputs.py` holds the columns, keys and cells of the results.
- `tools/check_answers.py` (part of `make check`): on the generated demo, answers made from its truth
  file (`tools/demo_answers.py`) pass `check` without a contradiction or a doubted value, and the
  numbers of the workbook equal the truth.

The Swift tools must also compile for macOS 14, with the SDK of macOS 15 (a call that is newer needs
`#available`; the newest SDK does not complain about every one):
`swiftc -typecheck -sdk .../MacOSX15.sdk -target arm64-apple-macos14.0 swift/common/*.swift swift/clip/main.swift`

Not proved: running on macOS 14, which was only compiled for. Languages other than English and Turkish
were read right on generated pictures, not in a real game. Sideways recordings are handled by the
tools but are not part of `make check`, and LibreOffice was never tried. How accurate the agent is
was measured only on small tests, mostly on short puzzle games, with keys that an AI made or checked.
