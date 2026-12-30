"""Command line: python3 -m gamedecon <command> ...

An agent answers, GameDecon measures, checks and writes (docs/ANSWERS.md):

  read         read the text of the recordings (--peek: one sheet first, to see the language)
  look         contact sheets of any stretch, with times; remembers what was looked at
               (--edges: the frames around every answered start, end and result)
  text         the text on screen, only where it changes; answered ads are left out
  track        how one number on screen changes (coins, moves, a timer), also per level
  boards       draw the counted grids of answers.json over their frames
  check        everything in answers.json that is contradictory or not looked at
  compare      where two answers of the same recording differ
  build        the workbook, clips and report from answers.json
"""
import argparse
import os
import sys
from typing import Optional, Sequence

from . import __version__
from .answers import ANSWERS_NAME, AnswersError
from .check import check
from .compare import compare
from .data import ScanFileError
from .deliver import DEFAULT_CLIP_SECONDS, deliver
from .look import draw_boards, look
from .reading import peek_recordings, read_recordings
from .textline import text_changes
from .tools import DEFAULT_JOBS, ScanSettings, ToolError, reading_lock
from .track import track

DEFAULT_OUT = "gamedecon-out"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gamedecon", description="Turn screen recordings of mobile games into a "
                                     "deconstruction workbook.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")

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

    read = commands.add_parser("read", help="read the text of the recordings")
    read.add_argument("videos", nargs="+", help="one or more recordings of one session, in order")
    read.add_argument("--out", default=DEFAULT_OUT, help="output folder")
    read.add_argument("--fresh", action="store_true", help="start over in the output folder")
    read.add_argument("--fps", type=float, default=4.0,
                      help="frames per second to read (default 4; 0 reads every frame)")
    read.add_argument("--width", type=int, default=0,
                      help="read frames scaled to this width (default 0: full size)")
    read.add_argument("--fast-ocr", action="store_true",
                      help="faster, less accurate text recognition")
    read.add_argument("--lang", default="en-US",
                      help="languages of the game, the main one first, comma separated, for "
                           "example ja-JP,en-US (default en-US)")
    read.add_argument("--peek", action="store_true",
                      help="read nothing yet: one sheet of pictures of the whole session, to see "
                           "in which language the game writes")
    read.add_argument("--jobs", type=int, default=DEFAULT_JOBS,
                      help="text-reading processes at a time (default %d)" % DEFAULT_JOBS)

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
    track.add_argument("--pattern", default="", help="where the number is, for example \"Moves "
                       "{number}\"")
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
    build.add_argument("--author", default="", help="name for \"Created by\" in the workbook")
    build.add_argument("--clips", choices=("short", "full", "none"), default="short",
                       help="short (default): at most --clip-seconds per attempt, its start and "
                            "its end; full: the whole attempt; none: no clips")
    build.add_argument("--clip-seconds", type=int, default=DEFAULT_CLIP_SECONDS,
                       help="the longest a short clip may be (default %d)" % DEFAULT_CLIP_SECONDS)
    return parser


# --- Commands -----------------------------------------------------------------------------

def answers_path(args: argparse.Namespace) -> str:
    """The game's answers.json lies next to its output folder."""
    return args.answers or os.path.join(os.path.dirname(os.path.abspath(args.out)), ANSWERS_NAME)


def command_read(args: argparse.Namespace) -> int:
    if args.peek:
        with reading_lock(args.out):
            peek_recordings(args.videos, args.out)
        return 0
    settings = ScanSettings(fps=args.fps, width=args.width, lang=args.lang, fast=args.fast_ocr)
    with reading_lock(args.out):
        read_recordings(args.videos, args.out, settings, args.jobs, args.fresh)
    return 0


def command_look(args: argparse.Namespace) -> int:
    return look(args.out, args.video, args.start, args.end, args.box, args.step, args.at,
                args.width, args.unseen, args.ranges, args.edges, answers_path(args))


def command_text(args: argparse.Namespace) -> int:
    return text_changes(args.out, args.video, args.start, args.end, args.box, args.find,
                        args.limit, answers_path(args), args.all)


def command_track(args: argparse.Namespace) -> int:
    return track(args.out, args.video, args.start, args.end, args.box, args.pattern, args.kind,
                 bool(args.decimals), args.json, places=3 if args.decimals == "3" else 0,
                 currency=args.currency, levels=args.levels, answers_path=answers_path(args),
                 game=args.game)


def command_boards(args: argparse.Namespace) -> int:
    return draw_boards(args.out, answers_path(args))


def command_check(args: argparse.Namespace) -> int:
    return check(args.out, answers_path(args))


def command_compare(args: argparse.Namespace) -> int:
    return compare(args.out, args.first, args.second)


def command_build(args: argparse.Namespace) -> int:
    deliver(args.out, answers_path(args), args.author, clips=args.clips,
            clip_seconds=args.clip_seconds)
    return 0


COMMANDS = {"read": command_read, "look": command_look, "text": command_text,
            "track": command_track, "boards": command_boards, "check": command_check,
            "compare": command_compare, "build": command_build}


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Parse the command line and run the command; errors end with a plain message."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(1)
    try:
        sys.exit(COMMANDS[args.command](args))
    except (ScanFileError, ToolError, ValueError, AnswersError) as error:
        sys.exit("gamedecon: %s" % error)
    except BrokenPipeError:            # the reader (head, less) has seen enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit("\ngamedecon: stopped. Run the same command again to continue where it stopped.")


if __name__ == "__main__":
    main()
