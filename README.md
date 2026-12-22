# GameDecon

Turn a screen recording of a mobile game into a game deconstruction in Excel.

![A screen recording goes in, a deconstruction workbook comes out](docs/how-it-works.png)

GameDecon reads the recording frame by frame with Apple's on-device text recognition
(Vision), works out which screen is shown at every moment, and writes a workbook with:

- every level, every attempt and its result (win, fail, quit), play time, retries
- where the time went: playing, menus, shop, ads
- every coin change and what caused it (reward, purchase, continue, booster)
- what each level's board looked like (grid size, colours, blockers)
- a short clip of every attempt, and a coverage report of anything it could not read

Every number is linked to the exact frame it came from.

It is two things: a command-line tool (Swift + Python) that does the reading and counting,
and a **Claude Code skill** that sets it up for a new game and writes a report.

## Requirements

- A Mac with macOS 15+ and the Xcode command line tools (`xcode-select --install`)
- Python 3.8+ (the one that comes with macOS is fine)
- Recommended: `python3 -m pip install --user openpyxl pillow numpy` (Excel workbook, contact
  sheets, board analysis)

Nothing else: no ffmpeg, no separate OCR engine, no account.

## Quick start with Claude Code

1. Clone this repo and open the folder in Claude Code.
2. Put your recording in `recordings/` (never uploaded; the folder is git-ignored).
3. Ask: *"Analyse recordings/my_game.mp4"*

The skill in `.claude/skills/gamedecon-rules/` takes it from there: it reads the recording,
writes the rules for the game, runs the analysis and writes `my-games/<game>/SESSION_REPORT.md`
next to the workbook. It never changes GameDecon's own code; if something looks wrong, it goes
into the report.

## Quick start in the terminal

```bash
make demo                                                     # try it on a generated demo
python3 -m gamedecon run recordings/my_game.mp4 --out my-games/my_game/out   # read the text
python3 -m gamedecon agent --out my-games/my_game/out          # let a model write the rules
python3 -m gamedecon analyze --out my-games/my_game/out --rules my-games/my_game/out/agent/rules.json
```

The workbook is `my-games/my_game/out/deconstruction.xlsx`.

## The rules agent

Every game looks different, so GameDecon needs a small rules file per game: which texts mean
which screen, where the coins and the level number are. An agent writes it ([every key](docs/RULES.md)). It looks at what
the recording shows, writes the rules, lets GameDecon try them on the whole recording, and
fixes what the coverage report points at, until nothing is left. The agent only writes rules;
every number still comes from the recording.

You can run the agent three ways:

| Way | Cost | Setup |
|---|---|---|
| Claude Code with the skill | your Claude plan | open the folder in Claude Code |
| Claude API: `gamedecon agent --model claude` | pay per use | `python3 -m pip install --user anthropic`, then `ant auth login` or `ANTHROPIC_API_KEY` |
| Local model: `gamedecon agent --model ollama:qwen3-vl:8b` | free | install [Ollama](https://ollama.com), then `ollama pull qwen3-vl:8b` |

`python3 -m gamedecon discover --out OUT` gives the same starting point with no model at all:
a summary of the recording and a draft rules file.

## Checking the results

- Read the **Coverage** sheet first: it lists every place GameDecon could not read or had to
  assume, with the time in the video.
- Before you share results: `ocr.jsonl`, `zoom.jsonl`, `frames.csv`, `discovery/`, `agent/`, and
  the frames, sheets and clips hold everything the screen showed, phone notifications
  included; do not share those.
- Open a contact sheet in `out/sheets/`: twelve frames of one attempt, each labelled with its
  time.
- Click a level number in the workbook to play its clip (or open `out/clips.html`).

## Speed

Reading text is the slow part of any screen-scraping pipeline. The usual way is to write every
frame to disk as an image and then run OCR on each file. GameDecon decodes the video on the
Mac's hardware decoder and reads the text in memory, in four processes at once, with no images
written to disk. Measured on an Apple M4 with a full-width (1170 x 2532) recording, same OCR
engine, best of three runs:

| | Frames per second | Speed |
|---|---:|---:|
| Frames to disk, then OCR (the usual approach) | 17.9 | 1x |
| GameDecon (default) | 45.6 | **2.5x** |
| GameDecon `--skip-unchanged` (skips frames that did not change) | 54.6 | **3.1x** |

An hour of gameplay is read in about 6 minutes. Faster settings are off until
`gamedecon verify` proves on your recording that they find exactly the same results.

## For developers

```bash
make          # build the Swift tools into bin/
make test     # unit tests and the Swift self-test (no video needed)
make check    # demo, regression, end-to-end and speed-up proofs
make bench    # speed of every way of reading text
```

The demo video is generated (`examples/make_demo_video.swift`) together with
`demo/demo.truth.json`, the exact script of what is in it; the end-to-end test checks that
GameDecon recovers that script. `docs/DESIGN_RULES.md` describes how the analysis decides,
`docs/HANDOVER.md` the last round of work.
