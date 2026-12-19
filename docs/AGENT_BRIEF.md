# GameDecon: brief for the next coding agent

You are taking over GameDecon, a small open-source tool that turns screen recordings of mobile games into structured data. Read this whole brief, then the code (it is short), then run `make demo` and `make test` before changing anything.

## The goal

**Give GameDecon a screen recording of a mobile game, and get back a complete, trustworthy, analysis-ready Excel workbook in the owner's deconstruction format (see item 3) of what happened in it: every screen, every level attempt and its result, every change in the game's currencies, and a description of each level's layout. Nothing should be missed, and every number should be traceable to the exact moment in the video it came from.**

Success looks like this. The owner records an hour of gameplay on an iPhone and runs one command. A few minutes later they open a workbook with these numbers, all of them correct and all of them shown with their timestamps:

- how long each level took, how many attempts it needed and how each attempt ended
- how much time went to playing, menus, the shop and ads
- how many coins were earned and spent, and on what
- what each level's board looked like

The owner can drop those numbers straight into a game deconstruction without checking the video by hand, except to look at the few places that GameDecon itself flagged as uncertain.

Everything below serves that goal. When a decision is unclear, choose the option that makes the output more complete, more correct and easier to trust.

## How to work: like a staff software engineer

This project will be public and read by other people, so the code matters as much as the results. Work carefully and deliberately, the way an experienced staff engineer would on a codebase they will own for years.

**Before writing code**

- Understand the current code and run it first. Write down your plan for each item (a short design note at the top of your pull-request summary is enough): the approach, the alternatives you considered, why you chose this one, and how you will prove it works.
- Measure before you optimize. Add a benchmark, record the numbers, then change the code.

**Code that people can read**

- Write code for the next person who reads it. Prefer clear, plain code over clever code. No dense one-liners, no nested comprehensions that need a second read, and no magic numbers without a named constant and a comment saying where the value comes from.
- Use small functions with one job each and names that say what they do (`parse_counter_value`, not `pcv`). Keep modules focused: decoding, text recognition, classification, timeline, economy, layout and reporting each live in their own place.
- Give every public function a short docstring that explains what it does and why it exists, including any non-obvious decision. Comments explain why, not what.
- Add type hints to every Python function, and use dataclasses for structured data instead of loose dictionaries.
- Keep the Swift tools in the same style: small functions, named constants, clear argument parsing and helpful error messages.
- Handle errors on purpose. Never swallow an exception silently. Either recover and record what happened in the coverage report, or stop with a message that says what went wrong and what to do.
- Keep one consistent style. Python follows PEP 8 with readable line lengths. Don't mix styles within a file.
- You may refactor the existing code for readability before adding features. Parts of it are compact and would benefit from it, for example the CSV writing in `report.py`. Keep behaviour identical while refactoring, and prove that with the tests.

**Proving it works**

- Every feature comes with tests that use synthetic data and assert exact results. Every bug fix comes with a test that would have caught the bug.
- Extend the generated demo video so that each new feature can be seen working end to end with `make demo`.
- Review your own changes before handing them over: read the diff as if someone else wrote it, remove leftovers and debug prints, and make sure the README matches the behaviour.

**Handing over**

- Work in small, logical steps, and give each step a clear commit message.
- At the end, write a summary covering what changed, why, what you measured before and after, what is still uncertain or untested, and what you would do next.

## Who it is for and why

The owner is a product intern in the mobile games industry who deconstructs games all the time, and GameDecon is their public GitHub project. Build it the way such a person needs it: a practical tool for real deconstruction work that also reads well as a portfolio piece for people in games, with outputs a product manager can use directly.

In practice, the owner does mobile game deconstructions like this: they play a game for an hour or more on an iPhone, record the screen, and then write an analysis of the game's design. That analysis needs hard numbers: how long each level takes, how often players fail, how many retries a level needs, how the soft currency (coins) flows in and out, what the shop and boosters cost, and how the levels themselves are built. Today most of that is collected by scrubbing through the video by hand.

The goal of GameDecon is to extract all of this automatically from the recording and produce an analysis-ready Excel workbook. The owner does not write code. They will run the tool from the terminal and read the outputs, so the outputs, the README and the error messages must be clear to a non-programmer.

## The most important rule: no missed data, no silent failures

The owner will use these numbers in real analyses, so a fast tool that quietly misses a level, a fail or a coin change is worse than a slow one. Efficiency matters, but never at the cost of completeness or correctness.

- **Accuracy before speed.** Every speed-up (regions of interest, skipping unchanged frames, scene-change mode, lower resolution, fast OCR) must be proven against a full baseline run before it becomes a default. Prove it by running the same recording with every frame sampled at full width and accurate OCR, then showing that the faster setting produces the same attempts, results and counter events. Until a speed-up has been proven like this, keep it optional.
- **Never drop data silently.** If a frame can't be decoded, a region can't be read, a number can't be parsed or a level has no result, keep the row and mark it (for example `result = unknown`, `confidence = low`, or a `problems` column). Every run must end with a coverage report that lists the share of frames that matched no screen, the gaps in the timeline longer than a few seconds, attempts without a result, counter values that could not be read, and frames that failed to decode or OCR. Print it in the terminal and include it in `report.md` and the Excel Summary sheet.
- **Fail loudly and resumably.** A crash in the middle of a long recording must never lose finished work. Extraction and OCR must be safe to rerun and continue where they stopped (OCR already does this; extend the same idea to every step). Errors must say in plain words what went wrong and what to do.
- **Keep the raw evidence.** `ocr.jsonl` and the frames (or a way to regenerate any frame from the video and timestamp) must stay available, so any number in the report can be traced back to the exact frame it came from. Add the frame time, and where possible the frame file, to every event row.
- **Detailed by default.** Default settings should favour completeness: enough frames per second to catch short screens (a result banner can be on screen for under a second), and accurate OCR. Faster settings are opt-in.

## How correctness is checked

Correctness is checked inside the project, not against any outside analysis:

- The demo video is generated, so its exact script (every screen, level, result and counter value) is known. Extend it whenever you add a feature, and make the tests assert that GameDecon recovers that script exactly.
- Every speed-up is compared with a full baseline run on the same recording, as described above.
- The coverage report shows what could not be read, so gaps are visible instead of hidden.

The owner will also run the code on one of their own recordings as a one-off test. Do not build anything that depends on an earlier analysis or compares against one. Give them exact commands in the README and a short "how to check the results" section that a non-programmer can follow, for example how to open the contact sheet of a level and see that the timeline matches the video. Never commit the owner's recordings or outputs; keep them outside the repository or in a folder listed in `.gitignore`.

## Constraints

- macOS only, and nothing to install beyond the Xcode command line tools and Python 3.8+. This is deliberate: video decoding uses AVFoundation and the hardware decoder, and text recognition uses Apple's Vision framework, so no ffmpeg or Tesseract is needed. Keep it that way for the core pipeline. Optional extras (Pillow for contact sheets, openpyxl for Excel) are fine if the tool still works without them and says clearly what is missing.
- Python must stay compatible with 3.9 (the system Python on the owner's Mac). No `match` statements and no `X | Y` type syntax.
- Game-specific knowledge belongs in the rules JSON, never in the code. The tool must work for any game after writing a rules file.
- Never commit real recordings, frames or anything that identifies a real person or account. The demo video is generated (`examples/make_demo_video.swift`) precisely so the repository needs no real footage. Tests use synthetic data.
- Do not publish to GitHub. When you are done, hand back the full code and a short summary of what changed, what was measured and what is still uncertain. The owner's other assistant will review it and upload it.

## Current state

```
swift/extract.swift    frames from video: fps sampling, hardware scaling, parallel JPEG writing, scene-change mode
swift/ocr.swift        Vision text recognition over a folder of frames -> JSON Lines; parallel; resumable
swift/audio.swift      loudness (RMS) per time window, streaming
gamedecon/data.py       loads ocr.jsonl into Frame objects (file name = <video>_<ms>.jpg)
gamedecon/rules.py      rules JSON -> classify each frame into (screen, level)
gamedecon/timeline.py   smoothing, screen runs, level attempts (with retries and results)
gamedecon/report.py     CSVs, summary.json, report.md, contact sheets
gamedecon/cli.py        `python3 -m gamedecon run | analyze | grep`
examples/              rules.example.json and the demo video generator
tests/                 unittest, synthetic OCR data
```

Pipeline: `extract` writes JPEG frames to disk, `ocr` reads them back and writes `ocr.jsonl`, and Python classifies frames and builds the timeline. `analyze` re-runs only the Python part, which takes about a second, so rules can be tuned quickly.

Measured on an Apple Silicon Mac with the 35-second demo video (540x1170, 30 fps):

- `extract`, every frame (1,050 frames): 0.46 s. The first version of this tool took 2.0–2.4 s for the same job.
- `extract --changes 6`: keeps 37 of 1,050 frames.
- `ocr`, accurate mode: about 50 ms per frame across all cores (140 frames in 6.9 s). This is the bottleneck.
- Python analysis: a few milliseconds. Rewriting the Python in C, C++ or C# would not make a measurable difference.

Real recordings are 1170 pixels wide or more and 30–60 minutes long, which means tens of thousands of frames, so OCR time is what matters.

## What to build next, in priority order

Each item lists what "done" means. Keep every change covered by a test that uses synthetic data, keep `make demo` working, and extend the demo video when a feature needs something new on screen (a coin counter, a timer, a board).

### 1. Faster OCR: read only what matters

- Let the rules file declare regions of interest (for example the coin counter box, the level label box, the centre of the screen where result banners appear). Pass them to Vision with `regionOfInterest`, or crop before recognition, so each frame reads a few small areas instead of the whole screen. Fall back to the full frame when no regions are declared.
- Skip OCR for a frame whose regions are visually identical to the previous frame's (reuse the tiny-thumbnail comparison from `extract.swift`, per region), and copy the previous result.
- Consider merging extract and OCR into one Swift process that decodes frames and recognizes text in memory, writing JPEGs only for frames that will be shown (contact sheets) or on request. This removes a full JPEG encode, disk write and decode for every frame.
- Done: the same results as today on the demo (`make test` plus a comparison of attempts.csv), and a benchmark script that prints frames per second before and after. Aim for at least 3x faster OCR on a full-width recording.

### 2. Numbers on screen: coins, timers, moves

- Add "counters" to the rules file, for example `{"name": "coins", "box": [...], "pattern": "..."}`. For each frame, parse the number in that box. Handle "1,250", "1.250", "12.5K" and "1M", and common OCR digit confusions (O/0, I/1, S/5, B/8).
- Clean the series: OCR noise shows up as single-frame spikes, so apply a median filter and drop changes that reverse on the next frame. Detect counting-up animations (the number ticking up after a win) and record only the final value.
- Turn the series into events: every change of a counter becomes an event with its time, the amount, the new balance and the screen it happened on. A rise on a win screen is a level reward, a drop in the shop is a purchase, and a drop during play could be a booster or a continue. The labels come from the screen classification, so they stay game-agnostic.
- Done: `counters.csv` (time series per counter) and `economy.csv` (events), plus an economy section in `report.md`: total earned and spent, earned per level, typical spend per fail or continue, and currency per minute of play.

### 3. Excel workbook in the owner's deconstruction format

The workbook is the main product, so its format is fixed. It must follow the layout of a reference level-by-level deconstruction workbook the owner works with (a 300-level breakdown of a block-puzzle game). Reproduce the structure and styling described below. Never copy the reference's content, author name or images. Every value in our workbook comes from the analysed recording, the rules file or the owner.

Game-specific columns (which boosters exist, which blockers or obstacles, which level metrics) are declared in the rules file, so the same format works for any game. Write it with openpyxl, as an optional dependency with a clear message when it is missing.

**Sheet 1: "Introduction"** (a cover page, no gridlines)

- A large merged title block across the top: "<Game name> <N> Level Deconstruction".
- Below it, "Created by <name>", taken from the rules file or a command-line option.
- One merged paragraph explaining what the document covers (game, number of levels, date of the recording).
- Three side-by-side merged boxes, one for each of the following sheets. Each box has the sheet's name as a heading and a short description of what that sheet documents, as a bullet list of its data points.
- A merged footer line saying the document is a personal deconstruction and is not affiliated with or endorsed by the game or its publisher.

**Sheet 2: "Level Design Deconstruction"** (one row per level)

- Row 1 holds merged group headers: A1:B1 for the author credit, then a group over the level metric columns, a group titled "Boosters Used" over the booster columns, and a group titled "Level Blockers" over the blocker columns.
- Row 2 holds the column headers. They are bold, centred and wrapped on a grey fill (`#999999`). The booster and blocker headers each show a small icon image above the name. Crop these icons automatically from the recording (the booster bar, or the first frame where the blocker appears), and fall back to the name only if no icon was found.
- Columns, in this order:
  - **A: "# Level (Click a level number to view the recorded gameplay)"**. The level number is a hyperlink to a short clip of that level's attempt. Cut the clips from the recording without re-encoding (AVFoundation passthrough export) into a `clips/` folder next to the workbook, and use relative links.
  - **B: Difficulty**, a drop-down with Normal, Hard and Very Hard (Excel data validation). Read it from the on-screen difficulty banner when the game shows one, and leave it as Normal otherwise.
  - **Level metric columns, declared in the rules.** The reference uses Level Play Time (sec), Level Timer (sec), Time Remaining at Completion, Initial Empty Paths, Board Size, Gate Count and Color Count. Play time comes from the timeline. The level timer and the time remaining come from the timer counter (item 2). Board size, counts and colors come from the layout analysis (item 4).
  - **One TRUE/FALSE column per booster**, showing whether it was used in that level.
  - **One TRUE/FALSE column per blocker type**, showing whether it appears in that level.
  - **Last column: Notes**, a wide column for the owner's own notes. GameDecon may pre-fill it with flags for anything uncertain.
- Freeze panes at C3, so the header rows and the level column stay visible.
- Conditional formatting: a three-color scale on each numeric metric column. Highlight "Time Remaining at Completion" when it is at or below a threshold from the rules (the reference uses 30 seconds with a green fill), since those are the levels that were close calls.
- Levels with several attempts get one row with the final, winning attempt's metrics, plus an Attempts column, or the attempts listed in Notes. Every attempt also appears in the Attempts sheet.

**Sheet 3: "Level Blockers Overview"** (one row per blocker type)

- Columns: Level Blockers (the icon), Name, First Introduction Level, Placement (for example Gate, Block or Path), and Description.
- GameDecon fills in the icon, the name and the first level the blocker appeared in. The placement and description come from the rules file, and are left blank for the owner when they are missing. When the game shows a tutorial popup introducing a blocker, put the popup's text in Description as a draft.
- Freeze panes at A3. The Description column is wide and wrapped.

**Sheet 4: "Boosters Overview"** (one row per booster)

- Columns: Booster (the icon), Name, Type (Gameplay or Pre-Level), First Introduction Level, and Design Purpose.
- Fill these the same way as the blocker sheet: detected values automatically, design text from the rules or blank, and tutorial popup text as a draft.

**Additional sheets, after these four**

- Attempts (every attempt with timestamps and results), Economy (currency events and running balance, from item 2), Screens (time per screen) and Coverage (everything that could not be read or was uncertain, with timestamps).
- These add to the four reference sheets and never change their layout.

**Done:** `python3 -m gamedecon run ...` produces the workbook and the clips folder. A test opens the generated file with openpyxl and checks the sheet names, the headers, the merged ranges, the frozen panes, the data validation, the conditional formatting and the hyperlinks. The demo video is extended with a timer, a difficulty banner, a booster bar and two blocker types, so `make demo` produces a complete example workbook.

### 4. Understanding the level: boards, blocks and shapes

This is the most open-ended item. Many puzzle games show a board made of colored blocks, tiles or pieces. The goal is to describe each level's layout automatically.

- Let the rules declare the board area (or detect it: the largest stable rectangle during play).
- For the first clear play frame of each attempt, segment the board into cells or objects. Start with simple, robust methods: color quantization (k-means in Lab space), grid detection (line projections or autocorrelation), and connected components. Vision's contour and rectangle detection (`VNDetectContoursRequest`, `VNDetectRectanglesRequest`) can help. Stay with Apple frameworks plus numpy and Pillow where possible. OpenCV is acceptable only as an optional extra.
- Detect which blocker types appear in each level and which boosters were used, for the TRUE/FALSE columns in item 3. Blocker types can be recognized by matching small reference icons (cropped once from the recording and listed in the rules) against the board. A booster counts as used when its remaining count in the booster bar drops, when its activation screen or overlay appears, or when its price is paid (item 2). Record the first level each blocker and booster appears in, for the overview sheets.
- Output per level: grid size, number of objects by color or type, and a small schematic image of the board. Compare the first and last frames of an attempt to estimate progress, such as how many blocks were cleared before a fail.
- Done: on a demo video with a generated board (extend `make_demo_video.swift`), the detected grid and color counts match the generated ground truth, and the levels sheet in Excel gains layout columns.

### 5. Robustness

- Replace frame-by-frame classification plus smoothing with a small state machine or HMM over screens, so impossible transitions (fail → win with no play in between) are corrected.
- Handle recordings that are split into several files (`v1`, `v2`, …) as one continuous session, and handle levels whose number never appears on screen (count levels by win screens instead).
- Use `bin/audio` as an extra signal: win and fail jingles are distinctive, and loud spikes help confirm result screens.
- Validate the rules file with clear errors (unknown keys, invalid regular expressions, boxes outside 0–1).
