# GameDecon for developers

## The structure since 0.3: the agent answers, the code checks

An agent looks at the recording and writes what it found into `answers.json`. The code does not
interpret a recording any more; it reads, shows, measures, checks and writes.

```
recordings --read--> OUT/ocr.jsonl, run.json --look, text, track--> the agent --> answers.json
                                                                        ^              |
                                                                        +--- check <---+
                                                                                       |
                                          deconstruction.xlsx, clips, report <--build--+
```

**Why.** In the rules way, one rules file per game drives code that interprets every frame. Every
new kind of game brought cases the code did not know, and a wrong result looked as sure as a right
one. On two recordings the code was never tuned on (two runs each, 187 questions), an agent with
nothing but the text and the frames was right in 99% of the answers, the rules way in 95%, at about
half the tokens (148k against 279k). What the agent still got wrong were places it had not looked at
closely, such as an ad between the last move and the win screen. Those can be found without knowing
the game, and that is the job of `check`.

| Part | Files | Job |
|---|---|---|
| Contract | `docs/ANSWERS.md`, `answers.py` | the keys; reads the file into typed objects and reports all problems of shape at once |
| Reading | `pipeline.py` (`read_recordings`), `tools.py`, `swift/` | text and sound into OUT; shared with the rules way |
| Tools for the agent | `look.py`, `edges.py`, `textline.py`, `track.py`, `stretch.py` | contact sheets of a stretch, counted grids over their frames; which frames show an edge; text changes; one number over time; naming a stretch or a moment |
| Checking | `check.py` with `check_sums.py`, `check_levels.py`, `check_values.py`, `check_edges.py` | contradictions and unseen places as questions: what the answers say about each other; balances, moves and timers against the text; starts, ends and results against the text |
| | `signs.py`, `findings.py`, `compare.py` | what the text of a recording says about its own game (level label, counters, win texts); questions, their ids and commands; differences between two answers |
| Delivery | `deliver.py`, and with the rules way `economy.py`, `cycles.py`, `report.py`, `workbook.py` | totals, workbook, clips, report |
| Instructions | `.claude/skills/gamedecon/SKILL.md` | how the agent works, in the order that needs the fewest pictures; the traps that caused wrong answers. No definitions: those are in `docs/ANSWERS.md` |

Two small files connect the parts: `OUT/looked.jsonl` (which moments and which part of the frame
every `look` showed, so that `check` knows what nobody looked at) and `OUT/boards_checked.json`
(each grid as it was drawn, so that `check` knows which boards were not drawn since they were last
changed).

Rules to keep:

- **The code knows no game.** A question of `check` must make sense for any game. When a new game
  goes wrong, first ask which contradiction would have shown it, or which trap is missing in the
  skill; do not add code that recognises the game.
- **The agent never computes.** Totals, play times and shares come from the entries, in one place.
- **Nothing is silent.** `check` asks, the agent looks and corrects or settles with a reason, and
  the settled questions are listed in the workbook.
- **Blank is not zero.** `deliver.py` writes 0 or FALSE only when the answers say so. "Earned 0"
  needs a money entry or a balance that stood still, a blocker FALSE needs a counted board.
- **What the answers mean is decided in `docs/ANSWERS.md`**, and `deliver.py` follows it: the time
  from a level's end to its result screen counts as result, a resumed ad adds time but no ad, a
  booster that lasts counts in every level it runs through and is one use, and a board without a
  grid still has its counts. Another game played inside a level that went on later keeps its own
  time, uses and money (`answers.interruptions`, `deliver.other_games`). What another currency gains
  within 5 s after a reset belongs to the cycle the reset closed.
- **A sum says what it rests on.** `CurrencyTotals.remarks` ("Not certain" in the report, a row in the
  Summary sheet) names an end balance that was added up instead of read, and the changes that are
  not sure.
- **Times are seconds everywhere in the new way**, also behind a recording's name: `v2:11.5`
  (`stretch.typed_moment`). Only `gamedecon frame`, of the rules way, reads `v2:11500` as milliseconds.
- **Personal text stays in.** `text` and `track` replace mail addresses (`stretch.without_addresses`);
  the workbook quotes nothing from the screen.
- **The rules way must not change with the new way.** Where both share code, the difference is an
  argument (`totals_of(small_amounts=)`) or `analysis.answered`.
- **`report.md` is short.** It lists open questions, unsure answers and unexplained time, and only
  counts the notes and settled questions, which stand in the Coverage sheet and `coverage.csv`.
- A new key goes into `docs/ANSWERS.md`, `answers.py` and the skill together.
- **The proof** is `tools/check_answers.py` (part of `make check`): on the generated demo, answers made
  from its truth file (`tools/demo_answers.py`) pass `check` without a contradiction or a doubted value,
  and the numbers of the workbook equal the truth.

The rules way (`run`, `discover`, `assess`, `agent`, `analyze`, `verify`; `docs/RULES.md`,
`docs/DESIGN_RULES.md`, skill `gamedecon-rules`) still works as before. The rest of this document is
about it.

## GameDecon 0.2: hand-over summary

This round implemented all five items of `docs/AGENT_BRIEF.md`. The pipeline now reads a
recording (or several files of one session), builds the timeline with a state machine,
follows coins, timers and booster counts, reads the board of every level, and writes the
deconstruction workbook in the owner's format. Every number carries the frame it came from,
and every run ends with a coverage report. The work is on branch `deconstruction-workbook`,
in small commits on top of the unchanged 0.1.0 import.

## Design notes, per item

### 1. Faster OCR

- **Approach.** A new `scan` tool decodes, samples and recognises text in memory, with no
  JPEG round trip. The pipeline cuts each video into time slices on whole sampling instants
  and runs four `scan` processes in parallel, then merges the slices into exactly the lines
  one process writes. `--regions` (read only the boxes the rules use) and `--skip-unchanged`
  (copy the result when the pixels did not change: 2x2-cell luma rule, a confirmation read and
  regular audit reads) are opt-in.
- **Alternatives measured first** (OCR probe, before any product code). Threads inside one
  process gave no speed-up: Vision recognises text on one serial queue per process, and 32 or
  more queued calls deadlocked. Reading regions alone was *slower* than one full-frame read
  (0.63x with three regions), because every recognition call has a large fixed cost. Apple's
  newer Swift-only `RecognizeTextRequest` crashed under concurrent region requests. Processes
  on time slices were the only route to the brief's 3x, so that became the default. It is not
  an accuracy trade-off.
- **Sampling.** One line per sampling instant on a fixed grid (k x 250 ms), not "the next
  stored frame". Phone recordings store no frames while the screen is static, so 0.1.0's lines
  were unevenly spaced and frame-count thresholds were wrong. Every line now stands for an
  exact duration, and the durations of a video add up to its length (unit-tested).
- **Proof.** The sliced scan equals one serial scan line for line (`tools/check_demo.py`), a
  scan killed mid-way and resumed equals an uninterrupted one, the 0.1.0 demo gives the 0.1.0
  attempts exactly, and `verify` compares every speed-up with an every-frame baseline.

### 2. Numbers on screen

- **Approach.** `numbers.py` reads whole tokens only: "1,25O" is repaired to 1250 (status
  `repaired`), never cut to 125; "30 Moves" is 30, not 30 million; "12.5" without a suffix is
  unparsed rather than guessed. `counters.py` keeps one reading per frame with a status that
  says why a value is missing (hidden on this screen, unparsed, clipped, low confidence) and
  cleans on time: spikes are removed only when both neighbours agree, currency count-ups become
  one change, and timers are never merged. `economy.py` labels each change from the screen
  roles (reward, purchase, continue, booster price, ad reward) and attributes it to the attempt
  whose window holds it.
- **Alternative rejected.** The brief's median filter moves a real change one line early, so the
  evidence frame of an event would show the old balance. Spike removal on neighbours does not.
- **Proof.** Unit tests for every format and confusion in the brief and for the traps the
  data-semantics review found; all eight economy events of the demo match the truth exactly
  (amount, balance, label, screen, level, attempt).

### 3. Excel workbook

- **Approach.** `workbook.py` writes the nine sheets. `columns.py` defines every table once for
  both the CSVs and the workbook, so the two cannot disagree. Unknown values are empty cells
  (never 0, never FALSE) with a sentence in Notes.
- **Recipes from the workbook probe** (rendered in Excel for Mac, Numbers and Quick Look):
  without a "blanks stay white" rule first, a "<= 30" highlight paints empty cells green;
  `showDropDown` must stay False; icons need an explicit size and offset. Sandboxed Excel for
  Mac can refuse to open linked clips it was not given access to, so `clips.html` links every
  clip as well.
- **Proof.** `tests/test_outputs.py` reopens the file and checks sheet order, both header rows,
  merged ranges, frozen panes, the drop-down, both conditional formats, hyperlinks, booleans,
  text starting with "=", and the behaviour without openpyxl or Pillow.

### 4. Boards

- **Approach.** Ported from a prototype measured before the build: the grid is found by
  folding edge-crossing profiles at candidate pitches, cell colours are clustered in Lab and
  named by hue, blockers are found by normalised cross-correlation of the rules' icons against
  resampled cells, and the end-of-attempt board is measured on the start lattice. The start
  board is the first play frame whose board equals the next one (it holds still).
- **Proof.** All six demo boards and all 200 degraded synthetic boards of the unit test are
  read exactly (grid, every cell, colour and blocker counts, groups, cleared cells).

### 5. Robustness

- A state machine with written rules (T1-T8 in `docs/DESIGN_RULES.md`), each with a unit test. It smooths
  short misreads, rejects impossible results (a win banner inside an ad right after a fail),
  assumes play before a result whose play was unreadable, and never invents or deletes a
  result otherwise. Quits, level changes, continues (paid and declined), several recording
  files (with the pause between them from the files' creation dates) and levels without a
  number (carried or counted by wins) are handled. Every correction is reported.
- Sound: win and fail jingles confirm result screens. All 6 results of the demo are confirmed;
  sound never changes a result.
- Rules validation lists every problem at once in plain words; 0.1.0 rules files stay valid.

## What changed

- `swift/`: tools in `swift/<tool>/main.swift` with shared helpers in `swift/common/`, all
  building without warnings. New `scan`, `grab` (the exact frame scan read, cropped on request)
  and `clip` (passthrough clips, across two files). `extract`, `ocr` and `audio` keep their
  0.1.0 behaviour (plus a rotation fix in extract and an explicit "no audio" exit code).
- `gamedecon/`: rewritten around shared dataclasses (`model.py`). New modules: `classify`,
  `numbers`, `counters`, `economy`, `features`, `layout`, `icons`, `audio`, `coverage`,
  `summary`, `columns`, `sheets`, `workbook`, `media`, `tools`, `pipeline`, `verify`,
  `framecmd`. New commands `verify`, `frame` and `check-rules`.
- `examples/`: a full demo session with sound, split into two files, and its exact truth
  file; version-2 demo rules; the two blocker icons. `--script classic` keeps the 0.1.0 video.
- `tests/`: 80 unit tests (synthetic data, no video), the 0.1.0 fixtures, and the
  end-to-end comparison with the demo truth. `tools/check_demo.py`, `tools/bench.py`.
- README rewritten for the owner: exact commands, "How to check the results", the coverage
  report explained, speed options with measured numbers.

## Measured before and after

Machine: Apple M4, macOS 26, Swift 6.3, Python 3.9.6.

- **Reading text, full-width 131 s demo, 4 frames per second, best of 3 rounds** (`make
  bench`): GameDecon 0.1 29.3 s (17.9 frames/s). 0.2 default (four processes) 11.5 s (45.6
  frames/s), **2.55x**. With `--skip-unchanged` 9.6 s, **3.06x**; `--quick` 12.7 s (2.31x:
  regions cost one recognition call each); `--fast-ocr` 5.1 s (5.75x). Every variant gave the
  same attempts, results, events and level rows as the every-frame reference (78.6 s).
- **The brief's 3x target is reached only with `--skip-unchanged`**, which is opt-in and proven
  on the demo, not yet on a real recording. The default is 2.55x. More processes did not help
  in the probe (the M4 has four performance cores).
- **Same text as 0.1.** The 0.1.0 demo gives the 0.1.0 attempts.csv exactly (classic
  regression in `make check`).
- **Demo, 540 px, two files:** sliced scan 10.6 s; every-frame reference 72.6 s; `--quick`
  IDENTICAL; `--fps 1` DIFFERENT (it misses the 0.6 s win banner of level 3, which turns
  level 3 and the unlabelled level 4 into wrong rows).
- **Analysis** (everything after reading text, including boards, clips, contact sheets and the
  workbook) takes a few seconds on the demo.
- **Tests:** 80 unit tests in 13 s (most of it the 200-board accuracy test); `make check`
  passes from a clean state in about 5 minutes.

## Bugs found and fixed during the work (each with a test)

- Level 2 played straight into level 3 without a screen in between became one attempt
  (`test_another_level_number_ends_the_attempt`).
- A tutorial popup that shows a booster's name counted as a use of the booster (activation
  text now counts on play screens only).
- One unreadable booster badge blanked every booster column; readability is now per booster.
  `verify` found this one: on regions, Vision reads the badge "x2" as "2".
- A booster that could not have been seen (no count, no activation text, no price) showed
  FALSE; it is now unknown (`test_the_workbook_follows_the_deconstruction_format`).
- The demo truth took a timer tick at the very end of a level that is never on screen
  (found by the end-to-end test).

## Uncertain or untested

- **No real iPhone recording was used.** Everything was measured on the generated demo and on
  synthetic data. Real game art (textures, light backgrounds, animated boards), variable frame
  rates and a long session are untested; the owner's one-off run is the first real test.
  Read its coverage report first.
- Board reading is proven only on flat, gapped cells like the demo's. Touching cells,
  blockers drawn on top of coloured blocks and gates between cells are not supported.
- Clip links: Excel for Mac may refuse to open them without folder access (`clips.html` is the
  fallback); Numbers drops them. LibreOffice was not available to test.
- Rotated (sideways-stored) recordings: the tools handle the transform, and the generator has
  `--rotate`, but no end-to-end run on a rotated video is part of `make check` yet.
- `--width`, `--changes` and `--fast-ocr` exist but were not proven with `verify`; keep them
  off until they are.
- The `skip_audit_mismatch` items are written as info; telling text wobble ("x0" vs "X0") from
  a real difference by re-classifying the audit frame is not implemented.

## What I would do next

1. Run it on one real recording, read the coverage report, and turn every surprise into a
   synthetic test and a demo scene.
2. Prove `--skip-unchanged` on that recording with `verify`; if it holds, make it the default
   (it is what reaches the brief's 3x).
3. Add a rotated part to `make check`, and a variable-frame-rate clip to the grab check.
4. Board detection for blockers on top of blocks and for gates, by sliding the icon over the
   whole board instead of only cell positions.

## Addendum: the rules agent

- `run` without `--rules` reads only the text; `discover` (no model) summarises the recording
  and writes a draft rules file; `assess` tries any rules file in about a second; `agent` lets
  a model improve the rules in a check-and-assess loop. The agent writes rules only, never
  numbers.
- Backends: Claude (Anthropic SDK; on Python 3.9 pip installs SDK 0.125, which was tested
  against a local stand-in server), Ollama (free, local; tested against a stand-in server), and
  the Claude Code skill `.claude/skills/gamedecon-rules` (no API key).
- Measured on the demo: the draft alone finds all 8 attempts and 8 coin changes and scores the
  same as the hand-written rules. Following the skill produced rules that pass all six
  end-to-end tests against the demo truth, after one real mistake (a board box drawn from a
  smaller level cut the 8-row board), which led to a new check that flags cut-off boards.
- Not tested: a real Claude API call (no credentials here) and a real local model (Ollama is
  not installed). Which free local vision model writes good rules is unmeasured; try it on
  the demo first and compare with `assess`.
