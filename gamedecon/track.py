"""`gamedecon track`: how one number on screen changes, for the agent to say what it means.

Reading a balance off pictures is where eyes fail: digits roll, a popup hides the counter, one
frame is misread. Here the text of every sample inside one box is read as a number, equal
readings in a row become a `Hold`, and what is no balance is taken out:

* a value seen on a single sample (a digit rolling by, a misread);
* a short value on the way from one lasting value to the next (counting up or down);
* a short value between two equal ones (a misread that lasted);
* quite other numbers between two equal large ones (an ad or another screen has its own number
  in the same place). These are listed, because only the agent can tell;
* another counter next to the one that is followed, when the box holds both.

What remains are the changes: the last frame of the old value, the first frame of the new one,
and how long no number could be read in between. Everything taken out is named below the list,
never hidden. A timer changes all the time, so for one the stretches are listed in which it
simply ran. With --levels the number is read once for every answered level instead: its first
value, and the one after the last move. Another game has its counter somewhere else, so --game
chooses the levels of one.
"""
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from .answers import Answers, LevelAnswer, free_of, interruptions, load_answers
from .counters import VALUE_STATUSES
from .framecmd import parse_box
from .model import Frame, FrameRef, Text
from .numbers import (NUMBER_PLACEHOLDER, ParsedNumber, compile_pattern, fold_cyrillic_lookalikes,
                      parse_number, parse_timer)
from .stretch import (Stretch, chosen_stretches, command, frames_of, read_text_of, seconds,
                      without_addresses)

LEAST_SAMPLES = 2             # a value on fewer samples in a row is no value
PASSING_MS = 1000             # a value shown for less than this may be a misread or part of a count-up
RESTING_MS = 500              # a value on the way that stands still this long is one of its own
LEAST_CONFIDENCE = 0.5
LEAST_BALANCE = 100           # a small count comes back to the same number by chance
OTHER_FACTOR = 2              # "quite another number": this many times larger or smaller
TIMER_SLACK_S = 1.6           # a timer may be this far off the time that passed
TIMER_GAP_MS = 5000           # a timer that was away for longer may be another one
AS_OFTEN = 0.8                # a counter read nearly as often as another is as likely the one meant
BESIDE = 0.02                 # of the frame: a number this near is "just outside the box"
OUTSIDE_GAP_MS = 5000         # numbers beside the box that are this close in time are one stretch
OUTSIDE_LASTS_MS = 5000       # ... and this long it must be to be named
MOST_NAMED = 5                # examples in one message
AFTER_END_MS = 1000           # the last move may show on the counter this long after the level's end
UNREAD_END_MS = 1000          # a counter not read for this long before the end may have gone on
SUFFIXES = "KMBTkbt"
CURRENCY_SIGNS = re.compile(r"(?:\b(?:US|CA|AU|R))?[$€£¥₺₹₽₩₴₫฿]")
_LAST_MARK = re.compile(r"\d([.,])(\d+)(?![\d.,]|\s?[KMBTkmbt]\b)")
_THREE_AFTER_ZERO = re.compile(r"(?<![\d.,])0([.,])\d{3}(?!\d)")
_CENTS = re.compile(r"\d[.,]\d{1,2}(?![\d.,]|\s?[KMBTkmbt]\b)")

Parser = Callable[[str], ParsedNumber]
Say = Callable[[str], None]


@dataclass
class Hold:
    """The same number on samples in a row."""
    value: float
    first: FrameRef
    last: FrameRef
    samples: int = 1

    @property
    def shown_ms(self) -> int:
        return self.last.session_ms - self.first.session_ms


@dataclass
class Ignored:
    """What was read but is not a value of the counter."""
    single: int = 0               # on one sample only
    passing: int = 0              # while counting up or down
    misread: int = 0              # short, between two equal values
    unread: Counter = field(default_factory=Counter)     # texts in the box that are no number
    repaired: Counter = field(default_factory=Counter)   # "1,25O as 1250"

    def sentence(self) -> str:
        parts = ["%d %s" % (count, text) for count, text in (
            (self.single, "value(s) on one sample only"),
            (self.passing, "value(s) passed while counting"),
            (self.misread, "short value(s) between two equal ones (misreads)"),
            (sum(self.unread.values()), "sample(s) with text that is no number")) if count]
        return "Ignored: %s." % "; ".join(parts) if parts else "Nothing was ignored."


# --- Reading ------------------------------------------------------------------------------

def number_parser(pattern: str, kind: str, decimals: bool, decimal_marks: str = "",
                  timer_format: str = "") -> Parser:
    """How the text in the box is read, as for a counter of a rules file. Billions, trillions and
    currency signs are understood too."""
    if pattern and "(" not in pattern:
        pattern = pattern.replace(NUMBER_PLACEHOLDER, "(" + NUMBER_PLACEHOLDER + ")")
    try:
        compiled = compile_pattern(pattern) if pattern else None
    except re.error as error:
        raise ValueError('--pattern %r is not a valid pattern: %s. Write it for example like '
                         '"Moves {number}"; put a backslash before ( ) $ + ? * and . when the '
                         "text itself holds them." % (pattern, error))
    if compiled is not None and not compiled.groups:
        raise ValueError('--pattern must say where the number is, for example "Moves {number}".')

    def parse(text: str) -> ParsedNumber:
        text = fold_cyrillic_lookalikes(text)
        if compiled is None:
            text = CURRENCY_SIGNS.sub(" ", text)
        if kind == "timer":
            return parse_timer(text, compiled, timer_format, decimals)
        return parse_number(text, compiled, decimals, SUFFIXES, decimal_marks)
    return parse


def decimal_marks_of(texts: Sequence[str]) -> str:
    """The marks that stand before a fraction in these texts: followed by one, two or more than
    three digits, or by three after a lone 0."""
    seen: Counter = Counter()
    for text in texts:
        found = _LAST_MARK.search(text)
        if found and len(found.group(2)) != 3:
            seen[found.group(1)] += 1
        elif _THREE_AFTER_ZERO.search(text):
            seen[_THREE_AFTER_ZERO.search(text).group(1)] += 1  # type: ignore[union-attr]
    return "".join(mark for mark, count in seen.items() if count >= LEAST_SAMPLES)


@dataclass
class Place:
    """One counter in the box: numbers that were read where the one before them stood."""
    at: Text                                                    # when last read
    samples: Set[Tuple[str, int]] = field(default_factory=set)  # (video, ms)
    height: float = 0.0

    def holds(self, text: Text) -> bool:
        side = (self.at.w + text.w) / 2 * 1.2
        return (abs(self.at.x + self.at.w / 2 - text.x - text.w / 2) <= side
                and abs(self.at.y + self.at.h / 2 - text.y - text.h / 2)
                <= max(self.at.h, text.h) * 0.75)

    def named(self) -> str:
        return "%.2f,%.2f (\"%s\")" % (self.at.x + self.at.w / 2, self.at.y + self.at.h / 2,
                                       without_addresses(self.at.s.strip()))


@dataclass
class Reading:
    """The numbers in the box on one sample, each with the place it belongs to."""
    frame: Frame
    numbers: List[Tuple[float, Place]]


def read_numbers(frames: Sequence[Frame], box: Sequence[float], parse: Parser, ignored: Ignored
                 ) -> Tuple[List[Reading], List[Place]]:
    """What every sample shows in the box, and the places where numbers stand."""
    readings: List[Reading] = []
    places: List[Place] = []
    for frame in frames:
        reading = Reading(frame, [])
        inside = [text for text in frame.texts if text.inside(box)]
        for text in inside:
            parsed = parse(text.s) if text.conf >= LEAST_CONFIDENCE else None
            if parsed is None or parsed.status not in VALUE_STATUSES or text.clipped:
                continue
            taken = [place for _, place in reading.numbers]
            place = next((one for one in places if one.holds(text)
                          and not any(one is other for other in taken)), None)
            if place is None:
                place = Place(text)
                places.append(place)
            place.at, place.height = text, max(place.height, text.h)
            place.samples.add((frame.video, frame.ms))
            value = float(parsed.value)  # type: ignore[arg-type]
            reading.numbers.append((value, place))
            if parsed.status == "repaired":
                ignored.repaired['"%s" as %s' % (parsed.token, _number(value))] += 1
        if inside and not reading.numbers:
            ignored.unread[inside[0].s.strip()] += 1
        readings.append(reading)
    return readings, places


def choose_places(places: Sequence[Place]) -> Tuple[List[Place], List[Place]]:
    """The places of the counter that is followed, and those of other counters next to it.

    The number that is read most often is followed; of two that are read about as often the
    larger written one. Where it is not visible, a number in another part of the box counts as the
    same counter on another screen, unless the two were ever read together."""
    if not places:
        return [], []
    most = max(len(place.samples) for place in places)
    ranked = sorted(places, key=lambda place: (
        len(place.samples) < AS_OFTEN * most,
        -place.height if len(place.samples) >= AS_OFTEN * most else -len(place.samples)))
    followed: List[Place] = []
    others: List[Place] = []
    for place in ranked:
        beside = any(len(place.samples & other.samples) >= LEAST_SAMPLES for other in followed)
        (others if beside else followed).append(place)
    return followed, others


def read_holds(readings: Sequence[Reading], followed: Sequence[Place]) -> List[Hold]:
    """The readings of the counter as holds of equal values, however long they were interrupted."""
    holds: List[Hold] = []
    for reading in readings:
        values = [value for place in followed for value, at in reading.numbers if at is place]
        if not values:
            continue
        # Two places of one counter on one sample are a screen sliding in: the value that was
        # there before is followed.
        value = holds[-1].value if holds and holds[-1].value in values else values[0]
        if holds and holds[-1].value == value:
            holds[-1].last = reading.frame.ref()
            holds[-1].samples += 1
        else:
            holds.append(Hold(value, reading.frame.ref(), reading.frame.ref()))
    return holds


@dataclass
class Beside:
    """A number just outside the box, and when it stood there while the box held none."""
    place: Place
    with_the_counter: int = 0     # samples on which the box held a number as well
    samples: int = 0
    stretches: List[Stretch] = field(default_factory=list)

    def add(self, frame: Frame) -> None:
        self.samples += 1
        last = self.stretches[-1] if self.stretches else None
        if last and last.video == frame.video and frame.ms - last.end_ms <= OUTSIDE_GAP_MS:
            self.stretches[-1] = Stretch(frame.video, last.start_ms, frame.ms)
        else:
            self.stretches.append(Stretch(frame.video, frame.ms, frame.ms))

    def lasting(self) -> List[Stretch]:
        return [part for part in self.stretches if part.length_ms >= OUTSIDE_LASTS_MS]


def just_outside(frames: Sequence[Frame], box: Sequence[float], parse: Parser) -> List[Beside]:
    """The numbers whose centre lies a little outside the box, the most frequent first. One that
    also stands there while the box holds a number is another number (the battery), not the
    counter in another place."""
    wide = (box[0] - BESIDE, box[1] - BESIDE, box[2] + BESIDE, box[3] + BESIDE)
    found: List[Beside] = []
    for frame in frames:
        near = [text for text in frame.texts if text.conf >= LEAST_CONFIDENCE and text.inside(wide)
                and parse(text.s).status in VALUE_STATUSES]
        inside = any(text.inside(box) for text in near)
        for text in near:
            if text.inside(box):
                continue
            one = next((one for one in found if one.place.holds(text)), None)
            if one is None:
                one = Beside(Place(text))
                found.append(one)
            one.place.at = text
            if inside:
                one.with_the_counter += 1
            else:
                one.add(frame)
    return sorted((one for one in found if one.with_the_counter < LEAST_SAMPLES),
                  key=lambda one: -one.samples)


# --- Cleaning -----------------------------------------------------------------------------

def _joined(holds: Sequence[Hold]) -> List[Hold]:
    """Neighbours with the same value become one hold."""
    result: List[Hold] = []
    for hold in holds:
        if result and result[-1].value == hold.value:
            before = result[-1]
            result[-1] = Hold(hold.value, before.first, hold.last, before.samples + hold.samples)
        else:
            result.append(hold)
    return result


def _is_passing(before: Hold, hold: Hold, after: Hold) -> bool:
    """True for a short value on the way between its neighbours, without a pause around it."""
    on_the_way = before.value < hold.value < after.value or before.value > hold.value > after.value
    return (on_the_way and hold.shown_ms < RESTING_MS
            and after.first.session_ms - hold.last.session_ms < PASSING_MS
            and hold.first.session_ms - before.last.session_ms < PASSING_MS)


def settled(holds: Sequence[Hold], ignored: Ignored, ticks: bool = False) -> List[Hold]:
    """The holds that are values of the counter. A timer `ticks`: its short values are real."""
    lasting = [hold for hold in holds if hold.samples >= LEAST_SAMPLES]
    if ticks and lasting and holds[-1] is not lasting[-1] and _went_on(lasting[-1], holds[-1]):
        lasting.append(holds[-1])     # the stretch ended just after this second began
    ignored.single += len(holds) - len(lasting)
    lasting = _joined(lasting)
    kept: List[Hold] = []
    for number, hold in enumerate(lasting):
        if kept and number + 1 < len(lasting) and hold.shown_ms < PASSING_MS:
            after = lasting[number + 1]
            if kept[-1].value == after.value:
                ignored.misread += 1
                continue
            # The value before may itself have been passed over, so the raw neighbour decides
            # whether there was a pause.
            if not ticks and _is_passing(lasting[number - 1], hold, after):
                ignored.passing += 1
                continue
        kept.append(hold)
    return _joined(kept)


def _went_on(before: Hold, after: Hold) -> bool:
    """True when a timer changed no more than time passed."""
    passed = (after.first.session_ms - before.first.session_ms) / 1000.0
    return abs(after.value - before.value) <= passed + TIMER_SLACK_S


def without_other_screens(holds: Sequence[Hold]) -> Tuple[List[Hold], List[Hold]]:
    """The holds of the counter itself, and those that belong to something else in its place: a
    balance that was 5000 before and is 5000 after was not 0 in between."""
    kept: List[Hold] = []
    others: List[Hold] = []
    at = 0
    while at < len(holds):
        kept.append(holds[at])
        following = at + 1
        while following < len(holds) and _is_other(holds[at].value, holds[following].value):
            following += 1
        if following < len(holds) and holds[following].value == holds[at].value:
            others += holds[at + 1:following]
            at = following
        else:
            at += 1
    return _joined(kept), others


def _is_other(balance: float, value: float) -> bool:
    return balance >= LEAST_BALANCE and (value * OTHER_FACTOR < balance
                                         or value > balance * OTHER_FACTOR)


# --- Timers -------------------------------------------------------------------------------

def timer_runs(holds: Sequence[Hold]) -> List[Tuple[Hold, Hold]]:
    """The stretches in which a timer ran (or stood still), as their first and last value. A new
    one begins where it jumps (restarted, time added, another timer) and after a pause in which it
    was not visible: the timer of the next level may well begin below the last value."""
    runs: List[Tuple[Hold, Hold]] = []
    direction = 0
    for hold in holds:
        if runs:
            first, last = runs[-1]
            change = hold.value - last.value
            sign = (change > 0) - (change < 0)
            hidden = hold.first.session_ms - last.last.session_ms > TIMER_GAP_MS
            if not hidden and _went_on(last, hold) and direction in (0, sign):
                runs[-1], direction = (first, hold), sign
                continue
        runs.append((hold, hold))
        direction = 0
    return runs


# --- gamedecon track ----------------------------------------------------------------------

@dataclass
class Tracker:
    """What to follow: the box, how its text is read, and what that reading left out."""
    box: Sequence[float]
    kind: str
    parse: Parser
    ignored: Ignored = field(default_factory=Ignored)
    rivals: List[Place] = field(default_factory=list)
    followed: Optional[Place] = None

    def holds(self, frames: Sequence[Frame]) -> List[Hold]:
        """The lasting values of the counter on these frames."""
        readings, places = read_numbers(frames, self.box, self.parse, self.ignored)
        followed, rivals = choose_places(places)
        self.rivals += [place for place in rivals if len(place.samples) >= LEAST_SAMPLES]
        self.followed = followed[0] if followed else self.followed
        return settled(read_holds(readings, followed), self.ignored, ticks=self.kind == "timer")


def make_tracker(frames: Sequence[Frame], box: str, pattern: str, kind: str, decimals: bool,
                 places: int, say: Say) -> Tracker:
    """The tracker for the options, after a look at how decimals are written in the box."""
    crop, marks = parse_box(box), ""
    parse = number_parser(pattern, kind, decimals)
    texts = [text.s for frame in frames for text in frame.texts if text.inside(crop)]
    if kind == "timer":
        # Where a clock with a colon is read, a number without one ("Level 8") is no timer.
        clocks = sum(":" in text and parse(text).status == "ok" for text in texts)
        return Tracker(crop, kind, number_parser(pattern, kind, decimals, timer_format="m:ss")
                       if clocks >= LEAST_SAMPLES else parse)
    if decimals and places == 3:
        marks = ".,"
    elif decimals:
        marks = decimal_marks_of(texts)
        doubt = next((text for text in texts for found in [_LAST_MARK.search(text)]
                      if found and len(found.group(2)) == 3 and found.group(1) not in marks
                      and "." not in text[:found.start(1)] and "," not in text[:found.start(1)]),
                     None)
        if doubt:
            say('NOT CLEAR: "%s" is read as a whole number with a grouping mark. If it has three '
                "decimals, use --decimals 3." % doubt.strip())
    return Tracker(crop, kind, number_parser(pattern, kind, decimals, marks))


def track(out_dir: str, video: str = "", start: str = "", end: str = "", box: str = "",
          pattern: str = "", kind: str = "number", decimals: bool = False, as_json: bool = False,
          places: int = 0, currency: str = "", levels: bool = False, answers_path: str = "",
          game: str = "") -> int:
    """Print how the number in the box changes, or what it was in every answered level."""
    if not box:
        raise ValueError("track needs --box x1,y1,x2,y2 around the number. Its place is printed "
                         "by: %s" % command("text", out_dir, "--find 'THE NUMBER'"))
    if as_json and kind == "timer" and not levels:
        raise ValueError("--json writes money entries; a timer has none. Leave it out, or add "
                         "--levels.")
    if game and not levels:
        raise ValueError("--game chooses among the answered levels: use it with --levels.")
    # With --json only the entries go to the output, so that it can be used as it is.
    say: Say = (lambda text: print(text, file=sys.stderr)) if as_json else print
    scan = read_text_of(out_dir)
    parts = chosen_stretches(scan, video, start, end)
    frames = [frame for part in parts for frame in frames_of(scan.frames, part)]
    tracker = make_tracker(frames, box, pattern, kind, decimals, places, say)
    if levels:
        answers = load_answers(answers_path, scan)
        chosen = levels_of(answers, game, say)
        # Everything said about the box is about these levels: other games have other numbers there.
        frames = [frame for frame in frames if any(
            level.start_ms <= frame.session_ms <= level.end_ms + AFTER_END_MS
            for level in chosen)]
        found = _track_levels(tracker, frames, answers, chosen, as_json, say)
    else:
        found = _track_changes(tracker, frames, as_json, currency, say)
    if not found:
        say("No number was read twice in a row in this box. See what is there: %s"
            % command("text", out_dir, "--box %s" % box))
        if as_json:
            print("[]")
    _say_what_was_left_out(tracker, frames, decimals, say)
    return 0 if found else 1


def _track_changes(tracker: Tracker, frames: Sequence[Frame], as_json: bool, currency: str, say: Say
                   ) -> bool:
    holds = tracker.holds(frames)
    others: List[Hold] = []
    if tracker.kind == "number":
        holds, others = without_other_screens(holds)
    if not holds:
        return False
    if tracker.kind == "timer":
        _print_timer(holds)
    elif as_json:
        _print_json([_money_entry(before, after, currency or "?", doubt)
                     for before, after, doubt in _changes(holds)])
        if not currency:
            say('Fill in "currency" (or repeat with --currency NAME).')
        say('"why" is only gain or spend, by the sign of the change: say what each one was.')
    else:
        _print_changes(holds)
    say("First %s at %s s (%s), last %s at %s s (%s)." % (
        _number(holds[0].value), seconds(holds[0].first.ms), holds[0].first.video,
        _number(holds[-1].value), seconds(holds[-1].last.ms), holds[-1].last.video))
    if others:
        say("Left out, because the number before and after is the same, so this is probably another "
            "screen: %s." % _some(["%s from %s to %s s (%s)" % (
                _number(other.value), seconds(other.first.ms), seconds(other.last.ms),
                other.first.video) for other in others], 4 * MOST_NAMED))
    return True


def _some(texts: Sequence[str], most: int = MOST_NAMED) -> str:
    rest = len(texts) - most
    return without_addresses("; ".join(texts[:most])) + ("; and %d more" % rest if rest > 0 else "")


def _say_what_was_left_out(tracker: Tracker, frames: Sequence[Frame], decimals: bool, say: Say
                           ) -> None:
    ignored = tracker.ignored
    say(ignored.sentence())
    unread = [text for text, _ in ignored.unread.most_common()]
    if unread and any(map(_CENTS.search, unread)) and not decimals and tracker.kind == "number":
        say("Some of them look like money with cents (%s): use --decimals."
            % _some(['"%s"' % text for text in unread if _CENTS.search(text)], 3))
    if ignored.repaired:
        say("Read with a letter taken for a digit (look at one): %s."
            % _some(["%s, %d sample(s)" % item for item in ignored.repaired.most_common()]))
    if tracker.rivals and tracker.followed:
        named = list(dict.fromkeys(place.named() for place in tracker.rivals))
        say("SEVERAL NUMBERS stand in this box. Followed: the one at %s. Not followed: %s. A smaller "
            "--box chooses." % (tracker.followed.named(), _some(named, 3)))
    inside = len(tracker.followed.samples) if tracker.followed else 0
    for one in just_outside(frames, tracker.box, tracker.parse):
        lasting = one.lasting()
        if lasting or one.samples >= max(2 * LEAST_SAMPLES, inside / 2.0):
            say("JUST OUTSIDE the box stands a number, with its centre at %s, on %d sample(s) without one "
                "inside%s. If it is the same counter, its changes are missing above: make --box "
                "larger." % (one.place.named(), one.samples, (": " + _some([
                    "%s %s-%s s" % (part.video, seconds(part.start_ms), seconds(part.end_ms))
                    for part in lasting])) if lasting else ""))


def _number(value: float) -> str:
    return "%d" % value if value == int(value) else "%.10g" % value


def _changes(holds: Sequence[Hold]) -> List[Tuple[Hold, Hold, str]]:
    """Every change, with a doubt when it goes back to an earlier large value."""
    earlier: Set[float] = set()
    found = []
    for before, after in zip(holds, holds[1:]):
        earlier.add(before.value)
        doubt = "it was %s before: a misread or another counter?" % _number(after.value) \
            if after.value in earlier and after.value >= LEAST_BALANCE else ""
        found.append((before, after, doubt))
    return found


def _money_entry(before: Hold, after: Hold, currency: str, doubt: str) -> Dict[str, object]:
    """One change as docs/ANSWERS.md wants it; what it was for is for the agent to say."""
    why = "gain" if after.value > before.value else "spend"
    if before.last.video != after.first.video:
        why = "between_recordings"
    entry = {"video": after.first.video, "at_s": after.first.ms / 1000.0, "currency": currency,
             "before": _plain(before.value), "after": _plain(after.value), "why": why}
    if doubt:
        entry.update(sure=False, note=doubt)
    return entry


def _print_json(entries: Sequence[Dict[str, object]]) -> None:
    print("[%s]" % ",\n ".join(json.dumps(entry, ensure_ascii=False) for entry in entries))


def _plain(value: float) -> float:
    return int(value) if value == int(value) else value


def _print_changes(holds: Sequence[Hold]) -> None:
    print("video  last old   first new      before       after      change  no number for")
    for before, after, doubt in _changes(holds):
        hidden = after.first.session_ms - before.last.session_ms
        notes = [doubt] if doubt else []
        if after.first.video != before.last.video:
            notes.append("between %s and %s" % (before.last.video, after.first.video))
        change = _number(round(after.value - before.value, 9))
        print("%-5s %9s   %9s %11s %11s %11s  %7s s%s" % (
            after.first.video, seconds(before.last.ms), seconds(after.first.ms),
            _number(before.value), _number(after.value),
            "+" + change if after.value > before.value else change,
            seconds(hidden), "  (%s)" % "; ".join(notes) if notes else ""))
    print("%d change(s)." % (len(holds) - 1))


def _print_timer(holds: Sequence[Hold]) -> None:
    print("      from            to    first shown  last shown  (in seconds)")
    before: Optional[Hold] = None
    for first, last in timer_runs(holds):
        hidden = first.first.session_ms - before.last.session_ms if before else 0
        print("%-3s %8s  %-3s %8s  %9s  %9s%s" % (
            first.first.video, seconds(first.first.ms), last.last.video, seconds(last.last.ms),
            _number(first.value), _number(last.value),
            "  (no timer for %s s before)" % seconds(hidden) if hidden > TIMER_GAP_MS else ""))
        before = last


# --- Every level --------------------------------------------------------------------------

def levels_of(answers: Answers, game: str, say: Say) -> List[LevelAnswer]:
    """The levels of the game that --game names; every level without it."""
    games = list(dict.fromkeys(level.game for level in answers.levels))
    if game:
        mine = [name for name in games if name.lower() == game.lower()] \
            or [name for name in games if game.lower() in name.lower()]
        if len(mine) != 1:
            raise ValueError("--game %r names %s of the answered games: %s." % (
                game, "more than one" if mine else "none", _some(['"%s"' % name for name in games])))
        return [level for level in answers.levels if level.game == mine[0]]
    if len(games) > 1:
        say("SEVERAL GAMES are answered, and a box is right for one: add --game with one of %s."
            % _some(['"%s"' % name for name in games]))
    return answers.levels


def _level_frames(frames: Sequence[Frame], level: LevelAnswer, answers: Answers, after_ms: int
                  ) -> List[Frame]:
    """The samples in which the level was played, and `after_ms` more: the last move is often read
    just after the moment that decides the level."""
    parts = free_of(level, interruptions(level, answers))
    if parts and parts[-1][1] == level.end_ms:
        parts[-1] = (parts[-1][0], level.end_ms + after_ms)
    return [frame for frame in frames
            if any(start <= frame.session_ms <= end for start, end in parts)]


def _track_levels(tracker: Tracker, frames: Sequence[Frame], answers: Answers,
                  levels: Sequence[LevelAnswer], as_json: bool, say: Say) -> bool:
    """One table: the first value in every level, and the last one at its end."""
    names = ("timer_start", "timer_left") if tracker.kind == "timer" else ("moves_start", "moves_left")
    after_ms = 0 if tracker.kind == "timer" else AFTER_END_MS
    entries = []
    titles = ["levels[%d] %s" % (level.index, level.name()) for level in levels]
    width = max(map(len, titles), default=0)
    if not as_json:
        print("%s %11s %9s %11s %9s" % (" " * width, names[0], "at", names[1], "at"))
    for title, level in zip(titles, levels):
        mine = _level_frames(frames, level, answers, after_ms)
        holds = tracker.holds(mine) if mine else []
        if not holds:
            if mine:
                say("%s %11s" % (title.ljust(width), "-"))
            continue
        first, last = holds[0], holds[-1]
        entries.append({"levels": level.index, names[0]: _plain(first.value),
                        names[1]: _plain(last.value)})
        if as_json:
            continue
        notes = ["answered %s" % _number(value) for value, read in (
            (getattr(level, names[0]), first), (getattr(level, names[1]), last))
            if value is not None and value != read.value]
        notes += ["goes from %s to %s at %s" % (_number(before.value), _number(after.value),
                                                seconds(after.first.ms))
                  for before, after in zip(holds, holds[1:]) if after.value > before.value]
        unread = level.end_ms - last.last.session_ms
        if unread > UNREAD_END_MS:
            notes.append("not read in the last %s s: look" % seconds(unread))
        print("%s %11s %9s %11s %9s%s" % (
            title.ljust(width), _number(first.value), seconds(first.first.ms), _number(last.value),
            seconds(last.first.ms), "  (%s)" % _some(notes) if notes else ""))
    if as_json and entries:
        _print_json(entries)
    if entries:
        say('"levels" is the position in the list of answers.json; "at" is when the value was first '
            "read.")
    return bool(entries)
