# GameDecon

Turn a screen recording of a mobile game into a game deconstruction in Excel.

![A screen recording goes in, a deconstruction workbook comes out](docs/how-it-works.png)

You give it a recording. An AI agent (Claude Code) looks at it the way you would and writes down
what happened; GameDecon does everything a program does better than an agent:

| The agent | GameDecon |
|---|---|
| looks at the frames | reads all text on screen, four times a second, on your Mac |
| says what it sees: levels, results, ads, boards, boosters, why coins changed | shows any moment, and follows a number such as coins or moves |
| looks again where something does not fit | finds contradictions, and places nobody looked at |
| writes a short report | computes every total and makes the workbook |

The agent decides what a screen means, so there is nothing to set up for a new game. It has been
tried on puzzle games, match-3, a lane runner, a dice adventure without levels, and rewarded apps.
Other kinds, such as strategy, live matches against others or landscape games, have not been tried.

## Requirements

- A Mac with macOS 15+ and the Xcode command line tools (`xcode-select --install`)
- Python 3.8+ (the one that comes with macOS is fine)
- `python3 -m pip install --user openpyxl pillow numpy` (Excel workbook, pictures, board analysis)
- [Claude Code](https://claude.com/claude-code)

Nothing else: no ffmpeg, no separate text recognition.

## Quick start

1. Clone this repo and open the folder in Claude Code.
2. Put your recording in `recordings/`. Several files of one session are fine.
3. Ask: *"Analyse recordings/my_game.mp4"*

The skill in `.claude/skills/gamedecon/` takes it from there. At the end you find in
`my-games/<game>/`:

- `out/deconstruction.xlsx`: the workbook
- `SESSION_REPORT.md`: the findings in plain words, and what stayed unsure
- `answers.json`: everything the agent answered ([every key](docs/ANSWERS.md))

If the result really matters, say so: a second agent then answers the same recording without seeing
the first one's answers, and the differences are settled by looking at the frames.

Expect the agent to open 25 to 40 sheets of small pictures for a recording of 10 to 30 minutes, and
about 50 for an hour.

The agent never changes GameDecon's own code; if something looks wrong, it goes into the report.

## What is in the workbook

- every level and every try: result (win, fail, quit), play time, moves or time left
- where the time went: playing, menus, shop, ads; how many ads, forced or chosen for a reward
- every change of a balance (coins, gems ...), what caused it, what paid it and what was bought
- what each level looked like: grid size, colours, pieces, blockers
- the boosters and blockers, the level in which each one first appears, and how often it was used
- a short clip of every try, and a sheet about what is not certain

An empty cell means that nobody could tell. 0 and FALSE mean that somebody looked.

Every entry has its time in the recording, so you can look it up.

## Checking the results

- Read "what stays unsure" in the report first. The **Coverage** sheet has the rest: every answer
  that is not sure, every doubt the agent looked at with the reason it gave, and its notes.
- Click a level number in the workbook to play its clip (or open `out/clips.html`), and compare a
  few levels yourself.
- Something wrong? Tell Claude Code which level or time. It looks again, corrects the answer and
  builds the workbook anew. Do not correct the workbook itself: the next build overwrites it.

## What not to share

Share `out/deconstruction.xlsx` and `SESSION_REPORT.md`; they hold what the agent wrote and small
pictures of boosters and blockers. The clips, the pictures, `ocr.jsonl` and `frames.csv` in
`my-games/<game>/out/` show or hold what was on the screen, phone notifications included: look
through them before you pass any on. Turn on "Do not disturb" before you record.

Recordings stay on your Mac; `recordings/` and `my-games/` are ignored by git. What the agent looks
at, single pictures and read text, goes to Claude like anything else in a Claude Code session.

## How accurate is it?

Both ways of using GameDecon were tried on two recordings (20 and 11 minutes, five games) that it
had never been tuned on, twice each, with 187 questions about levels, ads, coins and times:

| | Agent answers | Rules file (the older way, below) |
|---|---:|---:|
| Right answers | **99%** (371 of 374) | 95% (356 of 374) |
| Tokens per recording, average | **148,000** | 279,000 |

The agent had only the text and the frames then. The finished version, with the checks for
contradictions and unseen places, was given to ten fresh agents on five recordings (11 to 25
minutes; three had never been used before): 1089 of 1096 answers agreed with the key at the first
comparison. The other 7 were about where an ad begins or ends; the frames showed that the key was
the one to correct. It costs more than the bare test above, about 210,000 to 360,000 tokens for such
a recording, because it also covers boosters, all other screens, the checks and the report.

These are small tests, mostly on short puzzle games. Claude also made or checked the keys on the
frames; no independent person did.

## The older way: a rules file

Before, an agent described the game in a rules file ([every key](docs/RULES.md)): which text means
which screen, where the coins and the level number are. GameDecon's code then interpreted the whole
recording with it. This still works, and is useful without Claude Code, with a free local model, or
when many recordings of one game are to be read with the same rules.

```bash
make demo                                                     # try it on a generated demo
python3 -m gamedecon run recordings/my_game.mp4 --out my-games/my_game/out   # read the text
python3 -m gamedecon agent --out my-games/my_game/out          # let a model write the rules
python3 -m gamedecon analyze --out my-games/my_game/out --rules my-games/my_game/out/agent/rules.json
```

| Who writes the rules | Cost | Setup |
|---|---|---|
| Claude Code: ask for "the rules way" | your Claude plan | open the folder in Claude Code |
| Claude API: `gamedecon agent --model claude` | pay per use | `python3 -m pip install --user anthropic`, then `ant auth login` or `ANTHROPIC_API_KEY` |
| Local model: `gamedecon agent --model ollama:qwen3-vl:8b` | free | install [Ollama](https://ollama.com), then `ollama pull qwen3-vl:8b` |

`python3 -m gamedecon discover --out OUT` gives a summary of the recording and draft rules with no
model at all.

## Speed

Reading text is the slow part of any screen-scraping pipeline. The usual way is to write every frame
to disk as an image and then run OCR on each file. GameDecon decodes the video on the Mac's hardware
decoder and reads the text in memory, in four processes at once, with no images written to disk.
Measured on an Apple M4 with a full-width (1170 x 2532) recording, same OCR engine, best of three
runs:

| | Frames per second | Speed |
|---|---:|---:|
| Frames to disk, then OCR (the usual approach) | 17.9 | 1x |
| GameDecon (default) | 45.6 | **2.5x** |
| GameDecon `--skip-unchanged` (skips frames that did not change) | 54.6 | **3.1x** |

An hour of gameplay is read in about 6 minutes. Faster settings are off; with a rules file,
`gamedecon verify` proves on your recording whether they find exactly the same results.

## For developers

```bash
make          # build the Swift tools into bin/
make test     # unit tests and the Swift self-test (no video needed)
make check    # demo, regression, end-to-end proofs of both ways, and speed-up proofs
make bench    # speed of every way of reading text
```

The demo video is generated (`examples/make_demo_video.swift`) together with `demo/demo.truth.json`,
the exact script of what is in it. The end-to-end tests check that the rules way recovers that script,
and that right answers pass `gamedecon check` and give a workbook with the numbers of the script.
`docs/HANDOVER.md` explains how the parts fit together, `docs/ANSWERS.md` is the contract between
the agent and the code, and `docs/DESIGN_RULES.md` describes how the rules way decides.
