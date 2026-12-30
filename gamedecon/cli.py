"""Command line: python3 -m gamedecon <command> ...

  An agent answers, GameDecon measures, checks and writes (docs/ANSWERS.md):

  read         read the text and sound of the recordings
  look         contact sheets of any stretch, with times; remembers what was looked at
               (--edges: the frames around every answered start, end and result)
  text         the text on screen, only where it changes; answered ads are left out
  track        how one number on screen changes (coins, moves, a timer), also per level
  boards       draw the counted grids of answers.json over their frames
  check        everything in answers.json that is contradictory or not looked at
  compare      where two answers of the same recording differ
  build        the workbook, clips and report from answers.json

  The way of version 0.2, with a rules file per game (docs/RULES.md):

  run          recordings -> text -> timeline, economy, boards -> workbook, in one go
               (without --rules: only read the text, the first step for a new game)
  discover     summarise what the recording shows and write draft rules (no model)
  assess       try a rules file on the read text in about a second
  agent        let a model (Claude, or a free local model) write the rules file
  analyze      re-run everything after the text step (fast; use it while tuning rules)
  verify       prove that a faster setting finds the same as the complete baseline
  grep         find the frames whose text matches a pattern (handy for writing rules)
  frame        save any frame of a recording, a crop of it, or one board cell as an icon
  check-rules  check a rules file and list every problem
"""
import argparse
import json
import os
import re
import sys
from typing import List, Optional, Sequence

from . import __version__
from .data import ScanFileError, load_scan, parse_moment, timecode
from .rules import RulesError, load_rules
from .tools import DEFAULT_JOBS, ScanSettings, ToolError, reading_lock

DEFAULT_OUT = "gamedecon-out"


def add_scan_options(parser: argparse.ArgumentParser) -> None:
    """Options that decide how text is read (the same for run and verify)."""
    parser.add_argument("--fps", type=float, default=4.0,
                        help="frames per second to read (default 4; 0 reads every frame)")
    parser.add_argument("--width", type=int, default=0,
                        help="read frames scaled to this width (default 0: full size)")
    parser.add_argument("--fast-ocr", action="store_true",
                        help="faster, less accurate text recognition (prove it with verify)")
    parser.add_argument("--lang", default="en-US",
                        help="text languages, comma separated (default en-US)")
    parser.add_argument("--skip-unchanged", action="store_true",
                        help="do not read again what did not change (prove it with verify)")
    parser.add_argument("--regions", action="store_true",
                        help="read only the areas the rules look at (prove it with verify)")
    parser.add_argument("--quick", action="store_true",
                        help="shorthand for --regions --skip-unchanged")
    parser.add_argument("--changes", type=float, default=0.0,
                        help="copy frames that changed less than this (0-255; default off)")
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS,
                        help="text-reading processes at a time (default %d)" % DEFAULT_JOBS)


def add_clip_options(parser: argparse.ArgumentParser) -> None:
    """How much of the recording is copied as clips (one per attempt)."""
    parser.add_argument("--clips", choices=("short", "full", "none"), default="short",
                        help="short (default): at most --clip-seconds per attempt, its start and "
                             "its end; full: the whole attempt; none: no clips")
    parser.add_argument("--clip-seconds", type=int, default=60,
                        help="the longest a short clip may be (default 60)")


def scan_settings(args: argparse.Namespace) -> ScanSettings:
    regions = args.regions or args.quick
    return ScanSettings(fps=args.fps, width=args.width, lang=args.lang, fast=args.fast_ocr,
                        skip_unchanged=args.skip_unchanged or regions, changes=args.changes)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gamedecon", description="Turn screen recordings of mobile games into a "
                                     "deconstruction workbook.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")

    run = commands.add_parser("run", help="read the recordings and write every result")
    run.add_argument("videos", nargs="+", help="one or more recordings of one session, in order")
    run.add_argument("--rules", default="", help="the rules file of the game (without it, only "
                     "the text is read: the first step for a new game)")
    run.add_argument("--out", default=DEFAULT_OUT, help="output folder (default %s)" % DEFAULT_OUT)
    run.add_argument("--author", default="", help="name for \"Created by\" in the workbook")
    run.add_argument("--fresh", action="store_true", help="start over in the output folder")
    add_clip_options(run)
    add_scan_options(run)

    analyze = commands.add_parser("analyze", help="redo the analysis after editing the rules")
    analyze.add_argument("--out", default=DEFAULT_OUT, help="the folder of an earlier run")
    analyze.add_argument("--rules", required=True)
    analyze.add_argument("--ocr", default="", help="an ocr.jsonl elsewhere (GameDecon 0.1 style)")
    analyze.add_argument("--frames", default="", help=argparse.SUPPRESS)  # 0.1 option, not needed
    analyze.add_argument("--author", default="")
    add_clip_options(analyze)

    verify = commands.add_parser("verify", help="compare a faster setting with the baseline")
    verify.add_argument("videos", nargs="+")
    verify.add_argument("--rules", required=True)
    verify.add_argument("--out", required=True, help="folder for both runs and verify.md")
    verify.add_argument("--reference-fps", type=float, default=0.0,
                        help="frames per second of the reference (default 0: every frame)")
    verify.add_argument("--expect-different", action="store_true", help=argparse.SUPPRESS)
    add_scan_options(verify)

    grep = commands.add_parser("grep", help="list frames whose text matches a pattern")
    grep.add_argument("pattern")
    grep.add_argument("--ocr", required=True)
    grep.add_argument("--limit", type=int, default=40)

    frame = commands.add_parser("frame", help="save one frame, a crop, or a board cell icon")
    frame.add_argument("video")
    frame.add_argument("moment", help="12:34.5, v1:12500 or a frame name like v1_00012500.jpg")
    frame.add_argument("--out", required=True, help="the picture to write (.png or .jpg)")
    frame.add_argument("--box", default="", help="crop to x1,y1,x2,y2 (fractions of the screen)")
    frame.add_argument("--rules", default="", help="rules file, for --board-cell")
    frame.add_argument("--board-cell", default="", help="ROW,COL: cut one board cell as an icon")

    found = commands.add_parser("discover", help="summarise what the recording shows and "
                                "write draft rules (no model involved)")
    found.add_argument("--out", default=DEFAULT_OUT, help="the folder of a run")
    found.add_argument("--game", default="", help="the game's name, for the draft")

    trial = commands.add_parser("assess", help="try a rules file on the read text, in seconds")
    trial.add_argument("--out", default=DEFAULT_OUT, help="the folder of a run")
    trial.add_argument("--rules", required=True)

    agent = commands.add_parser("agent", help="let a model write the rules file")
    agent.add_argument("--out", default=DEFAULT_OUT, help="the folder of a run")
    agent.add_argument("--model", default="claude",
                       help="claude, claude:<model id> or ollama:<model name> (default claude)")
    agent.add_argument("--rounds", type=int, default=4, help="improvement rounds (default 4)")
    agent.add_argument("--game", default="", help="the game's name")
    agent.add_argument("--rules-out", default="", help="where to save the rules "
                       "(default OUT/agent/rules.json)")

    check = commands.add_parser("check-rules", help="check a rules file")
    check.add_argument("rules")
    add_answer_commands(commands)
    return parser


def add_answer_commands(commands: "argparse._SubParsersAction") -> None:
    """The commands around answers.json."""
    def command(name: str, text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=text)
        parser.add_argument("--out", default=DEFAULT_OUT, help="the folder of the recording")
        return parser

    def stretch(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--video", default="", help="v1, v2 ... (default: all, or v1 with a "
                                                        "time)")
        parser.add_argument("--from", dest="start", default="", help="from this time (12:34.5 or "
                                                                     "seconds)")
        parser.add_argument("--to", dest="end", default="", help="up to this time")
        parser.add_argument("--box", default="", help="only x1,y1,x2,y2 (fractions of the frame)")

    def answers(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--answers", default="", help="default: OUT/../answers.json")

    read = commands.add_parser("read", help="read the text and sound of the recordings")
    read.add_argument("videos", nargs="+", help="one or more recordings of one session, in order")
    read.add_argument("--out", default=DEFAULT_OUT, help="output folder")
    read.add_argument("--fresh", action="store_true", help="start over in the output folder")
    add_scan_options(read)

    look = command("look", "contact sheets of a stretch, with times")
    stretch(look)
    look.add_argument("--step", type=float, default=0.0, help="seconds between two pictures "
                      "(default: as fits one sheet, at least 0.25)")
    look.add_argument("--at", default="", help="these moments only, comma separated; with several "
                      "recordings: 880.5,v2:11.5")
    look.add_argument("--width", type=int, default=0, help="width of one picture in pixels")
    look.add_argument("--unseen", action="store_true", help="only what was not looked at yet")
    look.add_argument("--ranges", default="", help="several stretches on shared sheets: "
                      "53-58/0.25,v2:120-150/2 (from-to/step, a recording before the first time)")
    look.add_argument("--edges", nargs="?", const="all", default="", choices=("all", "unseen", "breaks"),
                      help="the frames around every answered start, end and result of levels and "
                           "ads (without levels: of breaks too); unseen: only those without a "
                           "picture yet; breaks: the starts and ends of breaks")
    answers(look)

    text = command("text", "the text on screen, where it changes")
    stretch(text)
    text.add_argument("--find", default="", help="only texts that match this pattern")
    text.add_argument("--limit", type=int, default=200, help="most lines to print")
    text.add_argument("--all", action="store_true",
                      help="also what is inside answered ads, and every line of quick stretches")
    answers(text)

    track = command("track", "how one number on screen changes")
    stretch(track)
    track.add_argument("--pattern", default="", help="pattern with {number}, as in rules files")
    track.add_argument("--kind", choices=("number", "timer"), default="number")
    track.add_argument("--decimals", nargs="?", const="auto", choices=("auto", "3"),
                       help="12.50 has cents; --decimals 3: 1.125 has three decimals")
    track.add_argument("--json", action="store_true", help="print the changes as money entries")
    track.add_argument("--currency", default="", help="with --json: the name of the currency")
    track.add_argument("--levels", action="store_true", help="one table with the first and last "
                       "value in every answered level (moves; a timer with --kind timer)")
    track.add_argument("--game", default="", help="with --levels: only the levels of this game")
    answers(track)

    answers(command("boards", "draw the counted grids over their frames"))
    answers(command("check", "what in answers.json is contradictory or not looked at"))
    compare = command("compare", "where two answers of the same recording differ")
    compare.add_argument("first")
    compare.add_argument("second")
    build = command("build", "the workbook, clips and report from answers.json")
    answers(build)
    build.add_argument("--author", default="")
    add_clip_options(build)


# --- Commands -----------------------------------------------------------------------------

def command_run(args: argparse.Namespace) -> int:
    from .pipeline import RunOptions, run
    run(RunOptions(videos=args.videos, rules_path=args.rules, out_dir=args.out,
                   settings=scan_settings(args), jobs=args.jobs,
                   regions=args.regions or args.quick, author=args.author, fresh=args.fresh,
                   clips=args.clips, clip_seconds=args.clip_seconds))
    return 0


def command_analyze(args: argparse.Namespace) -> int:
    from .pipeline import analyze
    analyze(args.out, args.rules, args.author, ocr_path=args.ocr, clips=args.clips,
            clip_seconds=args.clip_seconds)
    return 0


def command_verify(args: argparse.Namespace) -> int:
    from .verify import verify
    result = verify(args.videos, args.rules, args.out, scan_settings(args),
                    regions=args.regions or args.quick, jobs=args.jobs,
                    reference_fps=args.reference_fps)
    if args.expect_different:
        return 0 if result.verdict == "DIFFERENT" else 1
    return 0 if result.verdict.startswith("IDENTICAL") else 1


def command_grep(args: argparse.Namespace) -> int:
    pattern = re.compile(args.pattern, re.I)
    hits = 0
    for frame in load_scan(args.ocr).frames:
        found = [text for text in frame.texts if pattern.search(text.s)]
        if not found:
            continue
        print("%s %8s  %s" % (frame.video, timecode(frame.ms), " | ".join(
            "%s @(%.2f,%.2f)" % (text.s, text.x, text.y) for text in found)))
        hits += 1
        if hits >= args.limit:
            break
    return 0


def command_frame(args: argparse.Namespace) -> int:
    from .framecmd import save_frame
    path = save_frame(args.video, args.moment, args.out, args.box, args.rules, args.board_cell)
    print("wrote %s" % path)
    return 0


def command_check_rules(args: argparse.Namespace) -> int:
    rules = load_rules(args.rules)
    print("%s is valid: %d screen rules, %d counters, %d boosters, %d blockers." % (
        args.rules, len(rules.screens), len(rules.counters), len(rules.boosters),
        len(rules.blockers)))
    for warning in rules.warnings:
        print("  note: " + warning)
    return 0


def command_discover(args: argparse.Namespace) -> int:
    from .discover import (discover, discovery_report, draft_rules, example_frames,
                           write_discovery)
    ocr = os.path.join(args.out, "ocr.jsonl")
    if not os.path.exists(ocr):
        raise ValueError("There is no read text in %s. First run: python3 -m gamedecon run VIDEO "
                         "--out %s" % (args.out, args.out))
    scan = load_scan(ocr)
    found = discover(scan)
    folder = os.path.join(args.out, "discovery")
    os.makedirs(folder, exist_ok=True)
    write_discovery(found, os.path.join(folder, "discovery.json"))
    report = discovery_report(found)
    with open(os.path.join(folder, "discovery.txt"), "w", encoding="utf-8") as handle:
        handle.write(report + "\n")
    with open(os.path.join(folder, "rules.draft.json"), "w", encoding="utf-8") as handle:
        json.dump(draft_rules(found, args.game), handle, indent=1, ensure_ascii=False)
    pictures = example_frames(scan, found, os.path.join(folder, "frames"))
    print(report)
    print("\nWritten to %s: discovery.txt, discovery.json, rules.draft.json and %d example "
          "frames in frames/." % (folder, len(pictures)))
    return 0


def command_assess(args: argparse.Namespace) -> int:
    from .assess import assess, assessment_report
    ocr = os.path.join(args.out, "ocr.jsonl")
    print(assessment_report(assess(load_scan(ocr), load_rules(args.rules))))
    return 0


def command_agent(args: argparse.Namespace) -> int:
    from .agent import make_model, run_agent
    run_agent(args.out, make_model(args.model), rounds=args.rounds, game=args.game,
              rules_out=args.rules_out)
    return 0


def answers_path(args: argparse.Namespace) -> str:
    """The game's answers.json lies next to its output folder."""
    from .answers import ANSWERS_NAME
    return args.answers or os.path.join(os.path.dirname(os.path.abspath(args.out)), ANSWERS_NAME)


def command_read(args: argparse.Namespace) -> int:
    from .pipeline import RunOptions, read_recordings
    with reading_lock(args.out):
        read_recordings(RunOptions(videos=args.videos, rules_path="", out_dir=args.out,
                                   settings=scan_settings(args), jobs=args.jobs, regions=False,
                                   fresh=args.fresh))
    return 0


def command_look(args: argparse.Namespace) -> int:
    from .look import look
    return look(args.out, args.video, args.start, args.end, args.box, args.step, args.at,
                args.width, args.unseen, args.ranges, args.edges, answers_path(args))


def command_text(args: argparse.Namespace) -> int:
    from .look import text_changes
    return text_changes(args.out, args.video, args.start, args.end, args.box, args.find,
                        args.limit, answers_path(args), args.all)


def command_track(args: argparse.Namespace) -> int:
    from .track import track
    return track(args.out, args.video, args.start, args.end, args.box, args.pattern, args.kind,
                 bool(args.decimals), args.json, places=3 if args.decimals == "3" else 0,
                 currency=args.currency, levels=args.levels, answers_path=answers_path(args),
                 game=args.game)


def command_boards(args: argparse.Namespace) -> int:
    from .look import draw_boards
    return draw_boards(args.out, answers_path(args))


def command_check(args: argparse.Namespace) -> int:
    from .check import check
    return check(args.out, answers_path(args))


def command_compare(args: argparse.Namespace) -> int:
    from .compare import compare
    return compare(args.out, args.first, args.second)


def command_build(args: argparse.Namespace) -> int:
    from .deliver import deliver
    deliver(args.out, answers_path(args), args.author, clips=args.clips,
            clip_seconds=args.clip_seconds)
    return 0


COMMANDS = {"read": command_read, "look": command_look, "text": command_text,
            "track": command_track, "boards": command_boards, "check": command_check,
            "compare": command_compare, "build": command_build, "run": command_run, "discover": command_discover, "assess": command_assess,
            "agent": command_agent, "analyze": command_analyze, "verify": command_verify,
            "grep": command_grep, "frame": command_frame, "check-rules": command_check_rules}


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Parse the command line and run the command; errors end with a plain message."""
    from .agent import AgentError
    from .answers import AnswersError
    from .pipeline import PipelineError
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(1)
    try:
        sys.exit(COMMANDS[args.command](args))
    except (RulesError, ScanFileError, PipelineError, ToolError, ValueError, AgentError,
            AnswersError) as error:
        sys.exit("gamedecon: %s" % error)
    except BrokenPipeError:            # the reader (head, less) has seen enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit("\ngamedecon: stopped. Run the same command again to continue where it stopped.")


if __name__ == "__main__":
    main()
