"""`gamedecon text`: the text on screen as a timeline, one line where something changes.

The read text of an hour holds some 14,000 frames with a dozen texts each; nearly all of it says
the same as the frame before. This module follows every text from its first to its last frame
(a `Thread`) and prints a line when one appears. What is only noise is collapsed:

* one text read in several ways, or drifting over the screen, is one thread, shown in the
  spelling that was read most often;
* a text that is gone for a moment (an effect in front of it) did not leave;
* a text seen on a single sample is a misread or a flash; such texts are counted, not shown -
  unless --find asks for them or they hold a number in the words of a balance ("seen once");
* a number that changes in its place does not make a line for every step: its changes are shown
  as "25 > 19" with the next line, and a clock or a countdown as "1:59 ... 1:02". Values that show
  for one sample only (digits rolling) are passed over;
* a text that keeps leaving its place and coming back within seconds (a banner that shows two
  things in turn, a blinking button) is told once, with how often it came back and until when;
* the ads that answers.json already has are left out.

A long stretch is shown coarsely: texts that appear within a second share a line, its time is
rounded ("~995"), and where many texts change quickly (an ad, a store, a list that scrolls) one
line tells the whole stretch. A short stretch, one place or one pattern is shown with exact times.
What was left out is said below the lines. Mail addresses are never printed.
"""
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .answers import Answers, AnswersError, load_answers
from .framecmd import parse_box
from .model import Frame, ScanData
from .numbers import fold_cyrillic_lookalikes, parse_timer
from .signs import AD_WORDS, LEVEL_WORDS, fold, number_of
from .stretch import (Stretch, chosen_stretches, command, frames_of, read_text_of, seconds,
                      without_addresses)

LEAST_CONFIDENCE = 0.5
LEAST_SAMPLES = 2             # a text or a value on fewer samples in a row is a misread or a flash
CLOSE_UP_MS = 180000          # a stretch up to this long is shown frame by frame
SAME_WORDS = 0.7              # share of equal letters that makes two readings one text
NEAR = 0.03                   # of the frame: a number this close is the same number
COUNTER_STAYS_MS = 10000      # a number without words that stays this long is a counter
TICK_SLACK_S = 1.6            # a clock may be this far off the time that passed
LEAST_TICKS = 3               # so many steps in a row, a second apart, before a number is a clock
LEAST_VALUES = 3              # words around so many different numbers are those of a balance
LEAST_BALANCE = 100           # a smaller number on one sample says nothing,
LEAST_BARE_BALANCE = 1000     # and without words one has to be larger still
BACK_MS = 6000                # a text that is back in its place this soon takes turns with another
LEAST_TURNS = 3               # ... and is told once when it was there so many times in a row
BURST_GAP_MS = 4000           # lines that follow each other this quickly may be told as one
BURST_LINES = 4               # from this many on
BURST_TEXTS = 4               # with so many new texts (not numbers) a line on average
BURST_MS = 30000              # one line tells at most this much
BURST_CHANGES = 4             # changed numbers on such a line

_NUMBER = re.compile(r"\d[\d.,:]*")
# Digits that are a number, not a misread letter inside a word ("7OOM").
_VALUE = re.compile(r"(?<![^\W\d_xX])\d+(?![^\W\d_]{2})")
_NOT_A_WORD = re.compile(r"[^\w#]+")
# "1h 57m", "08m 16s", also with a letter read for a digit: a countdown to the next gift or spin.
# The second part is a number of its own: "20 Moves" and "3 Hits" are none.
_COUNTDOWN = re.compile(r"\d\s?[hmHM]\s?(?:\d[\dlIOo]?|[lIOo]\d)\s?[smSM]?(?![^\W_])")
# Texts whose number may count seconds: "Skip in 5", "24s left", "5 sec".
_SECONDS = re.compile(r"\bin\W{0,2}\d+\W*$|\d\s?s(ec\w*)?\b", re.I)
# Parts of what a game says about its own course. A line with one of them is never condensed.
_COURSE = ("complete", "cleared", "failed", "victory", "defeat", "gameover", "youwin", "youwon",
           "youlose", "youlost", "congrat", "outofmoves", "timesup", "tryagain", "moves",
           "goal", "balance",
           "tamamland", "kazand", "kaybett", "completad", "geschafft", "gewonnen", "verloren")


@dataclass(frozen=True)
class Detail:
    """How closely the timeline is told."""
    close: bool
    together_ms: int              # texts that appear within this time share a line
    away_ms: int                  # a text that was gone for longer appears again
    numbers_every_ms: int         # changed numbers wait this long for another line to join
    most_texts: int               # texts on one line; the others are counted


OVERVIEW = Detail(False, 1000, 3000, 3000, 9)
CLOSE_UP = Detail(True, 0, 1000, 0, 16)


@dataclass
class Value:
    """A number standing still in a thread: how it was written, and on how many samples."""
    digits: str
    text: str
    ms: int
    samples: int = 1


@dataclass
class Thread:
    """One text on screen from its first to its last frame."""
    key: str
    first_ms: int
    last_ms: int
    place: Tuple[float, float, float]     # centre x, centre y and height when last seen
    first_place: Tuple[float, float, float]
    samples: int = 0
    spellings: Counter = field(default_factory=Counter)
    values: List[Value] = field(default_factory=list)
    sure: bool = False            # read at least once without doubt
    came_back: int = 0            # how often it showed again in its place within BACK_MS
    until_ms: int = 0             # ... and when it left for good

    @property
    def is_number(self) -> bool:
        return not any(character.isalpha() for character in self.key)

    def text(self) -> str:
        """How to write it: a number as it was first, anything else as it was read most often."""
        if self.values:
            return self.values[0].text
        return self.spellings.most_common(1)[0][0]


@dataclass
class Event:
    """Something that belongs on a line: a new text, or a number that changed in its place."""
    ms: int
    thread: Thread
    before: str = ""              # with a changed number: what it was
    after: str = ""
    makes_a_line: bool = True
    until: str = ""               # the last value of a clock that then went on


@dataclass
class Line:
    video: str
    ms: int
    new: List[Event] = field(default_factory=list)
    changed: List[Event] = field(default_factory=list)
    end_ms: int = 0               # of a condensed line: where its stretch ends


@dataclass
class LeftOut:
    """What the lines do not show; said below them."""
    flashes: int = 0
    turns: int = 0                # texts that only came back once more
    loose: int = 0                # numbers without words that came and went between two lines
    doubted: Set[str] = field(default_factory=set)
    condensed: int = 0            # lines that were told as part of another
    ads: int = 0
    ads_ms: int = 0


# --- Following the texts ------------------------------------------------------------------

def text_key(text: str) -> str:
    """What stays the same when a text is read slightly differently or its number changes."""
    folded = _NUMBER.sub("#", fold_cyrillic_lookalikes(text).lower())
    return _NOT_A_WORD.sub("", folded)


def worth_following(key: str) -> bool:
    """Not a single letter, or a pattern read as letters ("III")."""
    return "#" in key or len(set(key)) > 1


def _alike(one: str, other: str) -> bool:
    """The same words, perhaps read differently."""
    return one == other or SequenceMatcher(None, one, other).ratio() >= SAME_WORDS


def _find(threads: Sequence[Thread], key: str, place: Tuple[float, float, float], taken: set
          ) -> Optional[Thread]:
    """The thread a text continues: the same words anywhere (they may move), a number only in
    its place, or nearly the same words in nearly the same place (read differently)."""
    best, best_distance = None, 9.0
    for thread in threads:
        if id(thread) in taken:
            continue
        distance = abs(thread.place[0] - place[0]) + abs(thread.place[1] - place[1])
        near = distance < max(NEAR, place[2])
        if thread.key != key:
            if not near or thread.is_number or not _alike(thread.key, key):
                continue
            distance += 1             # an equal text is always the better match
        elif thread.is_number and not near:
            continue
        if distance < best_distance:
            best, best_distance = thread, distance
    return best


def _add_value(thread: Thread, text: str, ms: int) -> None:
    digits = "".join(_VALUE.findall(text))
    if not digits:
        return
    if thread.values and thread.values[-1].digits == digits:
        thread.values[-1].samples += 1
    else:
        thread.values.append(Value(digits, text, ms))


def follow(frames: Sequence[Frame], away_ms: int, box: Optional[Sequence[float]] = None,
           pattern: Optional["re.Pattern[str]"] = None, left_out: Optional[LeftOut] = None
           ) -> List[Thread]:
    """Every text of the frames (of one recording), as threads in the order of their start.

    What the recogniser itself doubts is followed only when a place or a pattern was asked for."""
    threads: List[Thread] = []
    active: List[Thread] = []
    for frame in frames:
        active = [thread for thread in active if frame.ms - thread.last_ms <= away_ms]
        taken: set = set()
        for text in frame.texts:
            if box and not text.inside(box) or pattern and not pattern.search(text.s):
                continue
            key, sure = text_key(text.s), text.conf >= LEAST_CONFIDENCE
            if not worth_following(key):
                continue
            if not sure and not (box or pattern):
                if left_out is not None:
                    left_out.doubted.add(key)
                continue
            place = (text.x + text.w / 2, text.y + text.h / 2, text.h)
            thread = _find(active, key, place, taken)
            if thread is None:
                thread = Thread(key, frame.ms, frame.ms, place, place)
                threads.append(thread)
                active.append(thread)
            taken.add(id(thread))
            thread.last_ms, thread.place = frame.ms, place
            thread.samples += 1
            thread.spellings[text.s.strip()] += 1
            if sure or not thread.sure:
                _add_value(thread, text.s.strip(), frame.ms)
            thread.sure = thread.sure or sure
    return threads


def in_turns(threads: Sequence[Thread], left_out: LeftOut) -> List[Thread]:
    """The threads, where a text that came back to its place again and again is told once. What
    says something about the course of the game, or holds another number, is always news."""
    visits: List[List[Thread]] = []    # of one text each, in order of time
    recent: List[List[Thread]] = []
    for thread in threads:
        recent = [mine for mine in recent if thread.first_ms - mine[-1].last_ms <= BACK_MS]
        mine = None if thread.is_number or _tells_the_course(thread) else next(
            (one for one in recent if _comes_back(one[-1], thread)), None)
        if mine is None:
            mine = []
            visits.append(mine)
            recent.append(mine)
        mine.append(thread)
    kept = []
    for mine in visits:
        if len(mine) < LEAST_TURNS:
            kept += mine
            continue
        mine[0].came_back, mine[0].until_ms = len(mine) - 1, mine[-1].last_ms
        left_out.turns += len(mine) - 1
        kept.append(mine[0])
    return sorted(kept, key=lambda thread: thread.first_ms)


def _comes_back(before: Thread, thread: Thread) -> bool:
    far = abs(before.place[0] - thread.first_place[0]) + abs(before.place[1] - thread.first_place[1])
    return (before.last_ms < thread.first_ms and far < max(NEAR, thread.first_place[2])
            and [value.digits for value in before.values] == [value.digits for value in thread.values]
            and _alike(before.key, thread.key))


# --- What makes a line --------------------------------------------------------------------

def one_step(before: Value, after: Value) -> bool:
    """True when a number went up or down by one (a move, a second, the next level)."""
    return len(after.digits) < 10 and abs(int(after.digits) - int(before.digits)) == 1


def _clock_went_on(before: Value, after: Value) -> bool:
    """True when m:ss, or the clock of the phone (h:mm), changed as much as time passed."""
    first, second = parse_timer(before.text).value, parse_timer(after.text).value
    if first is None or second is None:
        return False
    passed, change = (after.ms - before.ms) / 1000.0, abs(second - first)
    return abs(change - passed) <= TICK_SLACK_S or change * 60 - 60 <= passed <= change * 60 + 1


def ticks(thread: Thread, values: Sequence[Value]) -> List[bool]:
    """For each value after the first: did only time pass since the one before?

    A clock (m:ss) and a countdown ("1h 57m 38s") are known by their look. Any other number has to
    go down or up by one a second several times in a row, and must not stand next to a word
    that says what it counts: moves, a stage and a level may follow each other as quickly."""
    pairs = list(zip(values, values[1:]))
    if any(_COUNTDOWN.search(value.text) for value in values):
        return [True for _ in pairs]
    may_count = thread.is_number or any(_SECONDS.search(value.text) for value in values)
    found = [":" in before.text + after.text and _clock_went_on(before, after)
             for before, after in pairs]
    run: List[int] = []
    for number, (before, after) in enumerate(pairs):
        steps = (may_count and ":" not in before.text + after.text and one_step(before, after)
                 and abs(after.ms - before.ms - 1000) < TICK_SLACK_S * 250)
        run = run + [number] if steps else []
        if len(run) >= LEAST_TICKS:
            for tick in run:
                found[tick] = True
    return found


def thread_events(thread: Thread, detail: Detail) -> List[Event]:
    """The thread's appearance, and the changes of its number between values that stood still. A
    clock that only went on makes no event; the event before it gets its last value."""
    # Loose numbers fly over the screen by the dozen; only one that stays is a counter, and
    # a new counter is often all the text that a new board shows.
    stays = thread.last_ms - thread.first_ms >= COUNTER_STAYS_MS
    events = [Event(thread.first_ms, thread,
                    makes_a_line=detail.close or stays or not thread.is_number)]
    values = thread.values[:1] + [value for value in thread.values[1:]
                                  if value.samples >= LEAST_SAMPLES]
    for before, value, ticked in zip(values, values[1:], ticks(thread, values)):
        if value.digits == before.digits:
            continue
        if ticked:
            events[-1].until = value.text
            continue
        # A loose number that goes down by one is most often a move, and a percentage is a
        # progress bar; "Stage 2" after "Stage 1" is news.
        quiet = "%" in value.text or thread.is_number and one_step(before, value)
        events.append(Event(value.ms, thread, before.text, value.text,
                            makes_a_line=detail.close or not quiet))
    return events


def lines_of(video: str, threads: Sequence[Thread], detail: Detail) -> Tuple[List[Line], int]:
    """The lines of one recording, and how many loose numbers came and went between two lines."""
    events = [event for thread in threads for event in thread_events(thread, detail)]
    lines: List[Line] = []
    waiting: List[Event] = []         # what did not make a line yet
    dropped = 0

    def add_line(ms: int) -> int:
        """One line with everything that waits. Returns how much of it is old news."""
        line = Line(video, ms)
        for item in waiting:
            if item.after:
                line.changed.append(item)
            elif item.thread.last_ms >= ms:
                line.new.append(item)
        gone = len(waiting) - len(line.new) - len(line.changed)
        waiting.clear()
        if line.new or line.changed:
            lines.append(line)
        return gone

    for event in sorted(events, key=lambda event: event.ms):
        due = _due(waiting)
        if due is not None and event.ms - due >= detail.numbers_every_ms:
            dropped += add_line(due)
        if lines and event.ms - lines[-1].ms <= detail.together_ms:
            (lines[-1].changed if event.after else lines[-1].new).append(event)
            continue
        waiting.append(event)
        too_soon = (event.thread.is_number and lines
                    and event.ms - lines[-1].ms < detail.numbers_every_ms)
        if event.makes_a_line and not too_soon:
            dropped += add_line(event.ms)
    if waiting:
        dropped += add_line(_due(waiting) or waiting[0].ms)
    return lines, dropped


def _due(waiting: Sequence[Event]) -> Optional[int]:
    """The time of the first waiting event that deserves a line of its own."""
    return next((event.ms for event in waiting if event.makes_a_line), None)


# --- Stretches in which many texts change quickly -------------------------------------------

def _tells_the_course(thread: Thread) -> bool:
    """A level, a result or a balance; also what was shown although it was seen once."""
    words = fold(thread.text())
    return (thread.samples < LEAST_SAMPLES or any(part in words for part in _COURSE)
            or any(words.startswith(word) and words[len(word):].isdigit() for word in LEVEL_WORDS))


def condense(lines: Sequence[Line], left_out: LeftOut) -> List[Line]:
    """Runs of lines that follow each other quickly, with many texts each and none about the
    course of the game, become one line."""
    result: List[Line] = []
    run: List[Line] = []

    def finish() -> None:
        texts = sum(not event.thread.is_number for line in run for event in line.new)
        if len(run) >= BURST_LINES and texts >= BURST_TEXTS * len(run):
            result.append(Line(run[0].video, run[0].ms, [event for line in run for event in line.new],
                               [event for line in run for event in line.changed], run[-1].ms))
            left_out.condensed += len(run)
        else:
            result.extend(run)
        run.clear()

    for line in lines:
        if run and (line.video != run[-1].video or line.ms - run[-1].ms > BURST_GAP_MS
                    or line.ms - run[0].ms > BURST_MS):
            finish()
        if any(_tells_the_course(event.thread) for event in line.new + line.changed):
            finish()
            result.append(line)
        else:
            run.append(line)
    finish()
    return result


# --- Texts seen once ------------------------------------------------------------------------

def _holds_a_balance(thread: Thread) -> bool:
    return bool(thread.values) and len(thread.values[0].digits) < 16 \
        and int(thread.values[0].digits) >= LEAST_BALANCE \
        and not _COUNTDOWN.search(thread.values[0].text)


def number_words(frames: Sequence[Frame]) -> List[str]:
    """The words that stood around a number again and again while its value changed ("you now have
    # coins"): what the game or its app says about a balance."""
    values: Dict[str, Counter] = defaultdict(Counter)
    for frame in frames:
        for text in frame.texts:
            if any(character.isdigit() for character in text.s):
                values[text.s][frame.video] += 1
    by_key: Dict[str, Set[str]] = defaultdict(set)
    for words, seen in values.items():
        key = text_key(words)
        if sum(seen.values()) >= LEAST_SAMPLES and sum(map(str.isalpha, key)) >= 3 \
                and key.count("#") == 1 and not _COUNTDOWN.search(words):
            by_key[key].add("".join(_VALUE.findall(words)))
    return [key for key, digits in by_key.items()
            if len([one for one in digits if one]) >= LEAST_VALUES]


def worth_showing_once(thread: Thread, words: Sequence[str], balances: Set[float]) -> bool:
    """A text on one sample that holds a balance: an answered one, or one in the same words as
    other values that were read for longer. Half of such a text may be hidden."""
    if not _holds_a_balance(thread):
        return False
    value = number_of(thread.text())
    if value in balances and (value >= LEAST_BARE_BALANCE or not thread.is_number):
        return True
    return not thread.is_number and any(_alike(thread.key, key) for key in words)


# --- Printing -----------------------------------------------------------------------------

def _shown(value: str, until: str) -> str:
    return "%s ... %s" % (value, until) if until else value


def _changes(events: Sequence[Event]) -> List[str]:
    """One entry per number: what it was before the first and after the last change."""
    first: Dict[int, Event] = {}
    last: Dict[int, Event] = {}
    for event in events:
        first.setdefault(id(event.thread), event)
        last[id(event.thread)] = event
    return ["%s > %s" % (event.before, _shown(last[key].after, last[key].until))
            for key, event in first.items() if event.before != last[key].after]


def _most_telling(events: Sequence[Event]) -> List[Event]:
    """The new texts of a condensed stretch: what marks an ad or a store first, then what stayed
    longest; each wording once."""
    ranked = sorted(events, key=lambda event: (
        fold(event.thread.text()) not in AD_WORDS, event.thread.is_number,
        event.thread.first_ms - event.thread.last_ms))
    wordings: Dict[str, Event] = {}
    for event in ranked:
        wordings.setdefault(event.thread.key, event)
    return list(wordings.values())


def format_line(line: Line, detail: Detail, with_place: bool) -> str:
    if line.end_ms:
        new = _most_telling(line.new)
        longest = sorted(line.changed, key=lambda event: event.thread.first_ms - event.thread.last_ms)
        kept = list(dict.fromkeys(id(event.thread) for event in longest))[:BURST_CHANGES]
        changes = [event for event in line.changed if id(event.thread) in kept]
    else:
        new = sorted(line.new, key=lambda event: (event.thread.is_number, -event.thread.place[2]))
        changes = line.changed
    left_out = len(new) - detail.most_texts
    new = sorted(new[:detail.most_texts],
                 key=lambda event: (round(event.thread.first_place[1], 2),
                                    event.thread.first_place[0]))
    parts = []
    for event in new:
        thread = event.thread
        text = without_addresses(_shown(thread.text(), event.until))
        if with_place:
            text += " @%.2f,%.2f" % thread.first_place[:2]
        if thread.samples < LEAST_SAMPLES:
            text += " (seen once)"
        elif thread.came_back:
            text += " (%d times, to %s)" % (thread.came_back + 1, seconds(thread.until_ms)
                                            if detail.close else "~%d" % (thread.until_ms // 1000))
        elif detail.close:
            text += " (to %s)" % seconds(thread.last_ms)
        if not thread.sure:
            text += " (doubtful reading)"
        parts.append(text)
    if left_out > 0:
        parts.append("+%d more" % left_out)
    changed = [without_addresses(change) for change in _changes(changes)]
    if changed:
        parts.append("[" + "; ".join(changed) + "]")
    return "%s %s  %s" % (line.video, _when(line, detail), " | ".join(parts))


def _when(line: Line, detail: Detail) -> str:
    """The time of a line. A coarse one is rounded, so that nobody takes it for an exact one."""
    if detail.close:
        return "%8s" % seconds(line.ms)
    if line.end_ms:
        return "%11s" % ("~%d-%d" % (line.ms // 1000, line.end_ms // 1000))
    return "%11s" % ("~%d" % (line.ms // 1000))


def text_changes(out_dir: str, video: str = "", start: str = "", end: str = "", box: str = "",
                 find: str = "", limit: int = 200, answers_path: str = "", everything: bool = False
                 ) -> int:
    """Print the text timeline of the stretches."""
    scan = read_text_of(out_dir)
    crop = parse_box(box) if box else None
    try:
        pattern = re.compile(find, re.I) if find else None
    except re.error as error:
        raise ValueError("--find %r is not a valid pattern: %s." % (find, error))
    parts = chosen_stretches(scan, video, start, end)
    close = bool(crop or pattern or sum(part.length_ms for part in parts) <= CLOSE_UP_MS)
    detail, left_out = CLOSE_UP if close else OVERVIEW, LeftOut()
    answers = _answers_of(answers_path, scan)
    words, balances = number_words(scan.frames), _balances(answers)
    lines: List[Line] = []
    for part in parts:
        frames = frames_of(scan.frames, part)
        least = min(LEAST_SAMPLES, len(frames))
        if not everything:
            frames = _without_ads(frames, answers, left_out)
        threads = []
        for thread in follow(frames, detail.away_ms, crop, pattern, left_out):
            if thread.samples >= least or thread.sure and (
                    pattern or worth_showing_once(thread, words, balances)):
                threads.append(thread)
            elif thread.sure:
                left_out.flashes += 1
            else:
                left_out.doubted.add(thread.key)
        if not (crop or pattern or everything):
            threads = in_turns(threads, left_out)
        found, dropped = lines_of(part.video, threads, detail)
        lines += [line for line in found if line.new or _changes(line.changed)]
        left_out.loose += dropped
    if not (close or everything):
        lines = condense(lines, left_out)
    for line in lines[:limit]:
        print(format_line(line, detail, bool(crop or pattern)))
    _say_what_is_missing(out_dir, lines, limit, left_out, parts, detail)
    return 0 if lines else 1


def _answers_of(path: str, scan: ScanData) -> Optional[Answers]:
    """The answers so far; None without a file, or while it has errors (`check` lists them)."""
    if not path or not os.path.exists(path):
        return None
    try:
        return load_answers(path, scan)
    except AnswersError:
        print("%s cannot be read yet (gamedecon check says why), so its ads are not left out."
              % path)
        return None


def _balances(answers: Optional[Answers]) -> Set[float]:
    if answers is None:
        return set()
    ends = [balance.value for currency in answers.currencies
            for balance in (currency.first, currency.last) if balance]
    return set(ends + [value for change in answers.money for value in (change.before, change.after)])


def _without_ads(frames: Sequence[Frame], answers: Optional[Answers], left_out: LeftOut
                 ) -> List[Frame]:
    """The frames outside the answered ads."""
    kept = list(frames)
    for ad in answers.ads if answers else ():
        outside = [frame for frame in kept if not ad.start_ms <= frame.session_ms < ad.end_ms]
        if len(outside) < len(kept):
            left_out.ads += 1
            left_out.ads_ms += sum(frame.duration_ms for frame in kept
                                   if ad.start_ms <= frame.session_ms < ad.end_ms)
        kept = outside
    return kept


def _say_what_is_missing(out_dir: str, lines: Sequence[Line], limit: int, left_out: LeftOut,
                         parts: Sequence[Stretch], detail: Detail) -> None:
    if not lines:
        print("No text stood still for %d samples in this stretch." % LEAST_SAMPLES)
    elif len(lines) > limit:
        print("%d of %d lines were not printed; go on with: --from %s:%s --to %s:%s (or a higher "
              "--limit)" % (len(lines) - limit, len(lines), lines[limit].video,
                            seconds(lines[limit].ms), parts[-1].video, seconds(parts[-1].end_ms)))
    if left_out.ads:
        print("Left out: %d answered ad(s), %s s in all. --all shows them."
              % (left_out.ads, seconds(left_out.ads_ms)))
    if left_out.flashes:
        print("Left out: %d text(s) that showed on one sample only (misreads and flashes); "
              "--find shows those that match." % left_out.flashes)
    if left_out.turns:
        print("Left out: %d text(s) that came back to their place within %d s; \"(5 times, to ...)\" "
              "says how often. --all shows each." % (left_out.turns, BACK_MS // 1000))
    if left_out.doubted:
        print("Left out: %d text(s) that were read with low confidence; --find and --box show those "
              "that stay." % len(left_out.doubted))
    if left_out.loose:
        print("Left out: %d number(s) without words that came and went between two lines."
              % left_out.loose)
    if left_out.condensed:
        print("%d lines were condensed into ranges (~from-to): their most telling texts only. "
              "--all shows every line." % left_out.condensed)
    if not detail.close:
        print("A time with ~ is COARSE (up to 1 s early; a changed number in [ ] up to %d s late). "
              "Do not copy it into answers.json; exact times for up to %d s: %s"
              % (detail.numbers_every_ms // 1000, CLOSE_UP_MS // 1000,
                 command("text", out_dir, "--from ... --to ...")))
