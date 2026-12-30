"""What check and compare have to say: findings with an id, a place and a command to look there.

A finding is either "wrong" (the answers cannot be true as they stand: correct them) or "look"
(a question: look at the pictures of one place, then correct the answers or settle the question).
Its id says what is asked: the kind, the name and the answered values it is about, and the place
in the recording ("level-up-4-9-v1-30.5"). So a settled question stays settled while the answer
stays the same, and comes back when the answer is another one. It never holds a position in a
list: correcting one entry does not rename the questions about the others.
"""
import math
import shlex
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Set, Tuple, Union

from .data import timecode
from .model import ScanData

WRONG, LOOK = "wrong", "look"

MARGIN_MS = 1500             # pictures begin and end this much around the place in question
MOST_PICTURES = 24           # as many as one contact sheet shows at a readable size
MANY_PLACES = 3              # so many places are worth a command that shows them all
STEP_S = 0.25                # recordings are sampled this finely; steps are multiples of it
STEP_MS = int(STEP_S * 1000)


@dataclass
class Finding:
    """One contradiction or question. Its text goes into shared outputs (the Coverage
    sheet), so it never quotes what the screen says: a player's name can be among it.
    """
    kind: str
    group: str                         # WRONG or LOOK
    text: str
    video: str = ""
    start_ms: int = 0                  # the place, in this video's own time
    end_ms: int = 0
    id: str = ""
    command: str = ""                  # what shows the place ("" = nothing to look at)
    moments: List[Tuple[str, int]] = field(default_factory=list)   # single pictures (recording,
    #                                    ms in it) instead of a stretch
    shown: List[Tuple[str, int, int]] = field(default_factory=list)   # the stretches to look at
    together: str = ""                 # findings with the same words here are printed as one


def quoted_out(out_dir: str) -> str:
    return shlex.quote(out_dir)


def seconds(ms: float) -> str:
    """Milliseconds as the seconds that answers.json and the commands use."""
    return ("%.2f" % (ms / 1000.0)).rstrip("0").rstrip(".")


def number(value: float) -> str:
    """A value as people write it: 157689, 12.5."""
    return ("%.4f" % value).rstrip("0").rstrip(".")


def checksum(words: Sequence[str]) -> str:
    """Four letters that change when any of the words changes."""
    return "%04x" % (zlib.crc32("|".join(words).encode("utf-8")) & 0xffff)


def step_for(start_ms: int, end_ms: int) -> float:
    """Seconds between the pictures of a stretch, fine enough to see what happens."""
    return max(1, math.ceil((end_ms - start_ms) / 1000.0 / MOST_PICTURES / STEP_S)) * STEP_S


def look_command(out_dir: str, video: str, start_ms: int, end_ms: int) -> str:
    """The command for a contact sheet of a stretch."""
    return "gamedecon look --out %s --video %s --from %s --to %s --step %g" % (
        quoted_out(out_dir), video, seconds(start_ms), seconds(end_ms),
        step_for(start_ms, end_ms))


Moment = Tuple[str, int]               # recording, milliseconds in it
Stretch = Tuple[str, int, int]


def look_at_command(out_dir: str, video: str, moments: Sequence[Moment]) -> str:
    """The command for single pictures, those of other recordings too ("v2:11.5")."""
    return "gamedecon look --out %s --video %s --at %s" % (quoted_out(out_dir), video, ",".join(
        ("" if name == video else name + ":") + seconds(ms) for name, ms in moments))


def look_ranges_command(out_dir: str, video: str, parts: Sequence[Stretch]) -> str:
    """The command for several stretches on shared sheets."""
    return "gamedecon look --out %s --video %s --ranges %s" % (quoted_out(out_dir), video, ",".join(
        "%s%s-%s/%g" % ("" if name == video else name + ":", seconds(start), seconds(end),
                        step_for(start, end)) for name, start, end in parts))


def look_edges_command(out_dir: str) -> str:
    """The command for all starts and ends of levels and ads that nobody has looked at."""
    return "gamedecon look --out %s --edges unseen" % quoted_out(out_dir)


Said = Union[float, str, None]


def slug(words: str) -> str:
    """A name as a part of an id: letters and digits, and "-" for everything between them."""
    return "-".join("".join(letter if letter.isalnum() else " " for letter in words.lower())
                    .split())


def id_of(kind: str, about: str, says: Sequence[Said], place: str) -> str:
    """kind, name, answered values, place."""
    values = [slug(one) if isinstance(one, str) else "none" if one is None else number(one)
              for one in says]
    return "-".join(part for part in [kind, slug(about)] + values + [place] if part)


class Book:
    """Collects findings; knows the recordings, so callers can speak in session time."""

    def __init__(self, out_dir: str, scan: ScanData) -> None:
        self.out_dir = out_dir
        self.videos = scan.videos
        self.findings: List[Finding] = []

    def place(self, session_ms: int) -> Tuple[str, int, int]:
        """(video, milliseconds in it, its length) of a moment of the session."""
        found = self.videos[0]
        for video in self.videos:
            if session_ms >= video.offset_ms:
                found = video
        return found.name, session_ms - found.offset_ms, found.duration_ms

    def when(self, session_ms: int, video: str) -> str:
        """A moment for a sentence that speaks of `video`: "11.5 s", or "11.5 s of v2"."""
        name, ms, _ = self.place(session_ms)
        return seconds(ms) + " s" + ("" if name == video else " of " + name)

    def add(self, group: str, kind: str, text: str, start: int, end: int = -1,
            about: str = "", says: Sequence[Said] = (), moments: Sequence[int] = (),
            command: str = "", together: str = "", parts: Sequence[Tuple[int, int]] = (),
            is_joint: bool = False) -> None:
        """A finding about the stretch `start` to `end` (session ms; end left out = a moment).

        `about` is the name of the thing it is about (a currency), `says` what the answers say
        there: both go into the id, so that another answer is another question. What is to be
        looked at is the stretch, or single `moments`, or several `parts`. One question about
        many places (`is_joint`) has no time in its id: `says` must tell the places apart.
        """
        video, start_ms, length = self.place(start)
        end_ms = min(length, start_ms + max(0, end - start))
        places: List[Moment] = []
        shown: List[Stretch] = []
        if moments:
            places = sorted(set(self.place(ms)[:2] for ms in moments), key=self._order_of)
            shown = [self._around(name, ms, ms, STEP_MS) for name, ms in places]
        else:
            for one, two in parts or [(start, end)]:
                name, first, _ = self.place(one)
                shown.append(self._around(name, first, first + max(0, two - one), MARGIN_MS))
        if command:
            shown = []                 # another tool, or a look that needs no stretch
        elif moments:
            command = look_at_command(self.out_dir, video, places)
        elif parts:
            command = look_ranges_command(self.out_dir, video, shown)
        else:
            command = look_command(self.out_dir, video, *shown[0][1:])
        place = video if is_joint else "%s-%s" % (video, seconds(start_ms)) \
            + ("-" + seconds(end_ms) if end_ms > start_ms and not moments else "")
        self.findings.append(Finding(kind, group, text, video, start_ms, end_ms,
                                     id_of(kind, about, says, place), command, places, shown,
                                     together))

    def _around(self, name: str, start: int, end: int, margin: int) -> Stretch:
        length = next(video.duration_ms for video in self.videos if video.name == name)
        return name, max(0, start - margin), min(length, end + margin)

    def _order_of(self, moment: Moment) -> Tuple[int, int]:
        return [video.name for video in self.videos].index(moment[0]), moment[1]

    def finish(self) -> List[Finding]:
        """The findings in order: what is wrong first, then by time. The same question is asked
        once; different ones that would have the same id are told apart by their words, all of
        them, so that none is settled by what was said about another."""
        ordered = sorted(self.findings, key=lambda one: (
            one.group != WRONG, bool(one.together), self.order(one)))
        texts: Dict[str, Set[str]] = defaultdict(set)
        single = []
        for one in ordered:
            if one.text not in texts[one.id]:
                texts[one.id].add(one.text)
                single.append(one)
        for one in single:
            if len(texts[one.id]) > 1:
                one.id += "-" + checksum([one.text])
        return single

    def order(self, one: Finding) -> Tuple[int, int]:
        names = [video.name for video in self.videos]
        return names.index(one.video) if one.video in names else 0, one.start_ms


def finding_lines(findings: Sequence[Finding], out_dir: str) -> List[str]:
    """The findings of one group for reading. Findings that say the same about many places
    (never looked at, not drawn) become one paragraph with one command."""
    lines: List[str] = []
    printed: List[Tuple[str, str]] = []
    for one in findings:
        key = (one.together, one.video)
        if one.together and key in printed:
            continue
        same = [other for other in findings if one.together
                and (other.together, other.video) == key]
        if len(same) > 1:
            printed.append(key)
            lines += _joined(same, out_dir)
            continue
        lines += ["  [%s] %s %s" % (one.id, one.video, _when(one)), "      " + one.text]
        if one.command:
            lines.append("      " + one.command)
    return lines


def _is_moment(one: Finding) -> bool:
    return one.end_ms - one.start_ms < 1000


def _seconds_of(one: Finding) -> str:
    return seconds(one.start_ms) if _is_moment(one) else "%s-%s" % (
        seconds(one.start_ms), seconds(one.end_ms))


def _when(one: Finding) -> str:
    codes = timecode(one.start_ms) if _is_moment(one) else "%s to %s" % (
        timecode(one.start_ms), timecode(one.end_ms))
    return "%s (%s s)" % (codes, _seconds_of(one))


def _joined(same: Sequence[Finding], out_dir: str) -> List[str]:
    """Many places with one thing to say: one line of places and one command that shows them all.
    Places that a look settles by itself need no ids."""
    first = same[0]
    moments = sorted(set(ms for one in same for ms in one.moments))
    places = [_seconds_of(one) + " s" + ("" if moments else " [%s]" % one.id) for one in same]
    commands = set(one.command for one in same)
    command = first.command if len(commands) == 1 else look_at_command(
        out_dir, first.video, moments) if moments else look_ranges_command(
        out_dir, first.video, sorted(set(part for one in same for part in one.shown)))
    return ["  [%d x %s] %s" % (len(same), first.kind, first.video), "      " + first.together,
            "      Places: " + ", ".join(places), "      " + command]


def all_places_lines(findings: Sequence[Finding], out_dir: str) -> List[str]:
    """One command per recording for all places of several questions; [] when there are few."""
    lines = []
    for video in sorted(set(part[0] for one in findings for part in one.shown)):
        joined: List[Stretch] = []
        for name, start, end in sorted(part for one in findings for part in one.shown
                                       if part[0] == video):
            if joined and start <= joined[-1][2]:
                joined[-1] = (name, joined[-1][1], max(end, joined[-1][2]))
            else:
                joined.append((name, start, end))
        if len(joined) >= MANY_PLACES:
            lines.append("      " + look_ranges_command(out_dir, video, joined))
    return lines
