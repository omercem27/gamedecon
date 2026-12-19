"""Command line: python3 -m gamedecon <command> ...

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
from .tools import DEFAULT_JOBS, ScanSettings, ToolError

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
    return parser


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


COMMANDS = {"run": command_run, "discover": command_discover, "assess": command_assess,
            "agent": command_agent, "analyze": command_analyze, "verify": command_verify,
            "grep": command_grep, "frame": command_frame, "check-rules": command_check_rules}


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Parse the command line and run the command; errors end with a plain message."""
    from .agent import AgentError
    from .pipeline import PipelineError
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(1)
    try:
        sys.exit(COMMANDS[args.command](args))
    except (RulesError, ScanFileError, PipelineError, ToolError, ValueError, AgentError) as error:
        sys.exit("gamedecon: %s" % error)
    except KeyboardInterrupt:
        sys.exit("\ngamedecon: stopped. Run the same command again to continue where it stopped.")


if __name__ == "__main__":
    main()
