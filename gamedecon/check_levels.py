"""Level numbers and levels that were missed: the answers against the numbers and texts on screen.

A level's number stands on screen while it is played, and often on its win screen or on the button
that starts the next one. What stands there while the answered levels of a game are played (its
number, "Moves", "Goals") tells where a level was played that nobody answered.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .answers import PLAY, Answers, LevelAnswer, Span, free_of
from .findings import LOOK, Book, seconds
from .signs import (BRIDGE_MS, HUD_SHARE, LevelLabel, Mark, Part, Point, Screen,
                    is_near, learn_label, level_named, play_parts, point_of)

OTHER_NUMBER_MS = 3000       # a level label that contradicts the answer for this long
MISSED_LEVEL_MS = 2000       # a level label with a number nobody answered
NAMED_LEVEL_MS = 10000       # ... or a text like "Level 7" at an unknown place
HUD_TOP = 0.3                # ... in this upper part of the screen
NAMED_SHARE = 0.5            # ... or on this share of a level's play
NAMED_MS = 1000              # "Level 7" for this long between two levels is no misread digit
JUST_BEFORE_MS = 10000       # ... and this near before a start it names the level that starts
SHIFTED = 3                  # a place that names a wrong number after so many levels

HIDDEN_MS = 5000             # the texts of the play for this long where no level is answered
AFTER_LEVEL_MS = 15000       # ... or for this long, when they only stay after a level
AWAY_MS = 3000               # ... from which nothing else than an ad parts them for this long
FALLS = 5                    # a number that falls by one so many times counts moves
FALL_MS = 20000              # ... with no longer pause than this
MOST_MOVES = 99
CLOCK_SLIP = 0.25            # as many seconds as steps, but for this share: a clock
TOGETHER = "The screen shows a level where none is answered. Were these levels played?"


def check_levels(answers: Answers, screen: Screen, asked: Sequence[Part], book: Book
                 ) -> List[Part]:
    """The answered level numbers against those on screen, and levels that are not answered.
    `asked` = stretches beside a level that are asked already, as a start or end. Returns them
    with those that are asked as missed levels."""
    gaps = _gaps(answers, screen)
    labels = []
    for game in sorted(set(level.game for level in answers.levels)):
        levels = [level for level in answers.levels if level.game == game]
        label = learn_label(screen, levels, answers)
        if label.shift:
            _ask_shift(game, levels, label.shift, "In most levels%s the screen reads a number",
                       book)
        elif not _check_named_between(game, levels, gaps, screen, book):
            _check_files(levels, gaps, screen, book)
        if not label.shift and not label.places:
            for level in levels:
                _check_named(level, screen.within(play_parts(level, answers)), screen, book)
        if label.places:
            labels.append(label)
            for level in levels:
                _check_label(level, play_parts(level, answers), label, screen, book)
    asked = list(asked) + _check_missed(gaps, labels, screen, book)
    asked += _check_hidden(answers, gaps, asked, screen, book)
    asked += _check_falling(gaps, asked, screen, book)
    _check_play_without_levels(answers, screen, book)
    return asked


@dataclass
class Gap:
    """The time between two answered levels."""
    start: int
    end: int
    before: Optional[LevelAnswer]
    after: Optional[LevelAnswer]
    parts: List[Part]                  # without ads and without games that have no levels


def _gaps(answers: Answers, screen: Screen) -> List[Gap]:
    left = [(0, screen.times[-1] + 1)]
    for level in answers.levels:
        left = _without(left, level)
    others: List[Span] = list(answers.ads) + [one for one in answers.breaks if one.what == PLAY]
    gaps = []
    for start, end in left:
        parts = [(start, end)]
        for other in others:
            parts = _without(parts, other)
        gaps.append(Gap(start, end, max(
            (level for level in answers.levels if level.end_ms <= start), default=None,
            key=lambda level: level.end_ms), next(
                (level for level in answers.levels if level.start_ms >= end), None), parts))
    return gaps


def _without(parts: Sequence[Part], other: Span) -> List[Part]:
    return [piece for start, end in parts for piece in (
        (start, min(end, other.start_ms)), (max(start, other.end_ms), end)) if piece[1] > piece[0]]


# --- The number of an answered level -----------------------------------------------------------

def _ask_shift(game: str, levels: Sequence[LevelAnswer], shift: int, where: str, book: Book
               ) -> None:
    book.add(LOOK, "level-numbers-shifted", "%s %d %s than the answers." % (
        where % (" of " + game if game else ""), abs(shift), "higher" if shift > 0 else "lower"),
             levels[0].start_ms, about=game, says=(shift, levels[0].level),
             moments=[level.start_ms + 1000 for level in levels[:4]])


def _check_label(level: LevelAnswer, parts: Sequence[Part], label: LevelLabel,
                 screen: Screen, book: Book) -> None:
    """One level: does the screen show another number for a while?"""
    if level.level is None:
        return
    shown: Dict[int, List[int]] = defaultdict(list)
    for index in screen.within(parts):
        value = label.read(screen.frames[index])
        if value is not None:
            shown[value].append(index)
    for value, frames in sorted(shown.items()):
        total = sum(screen.frames[index].duration_ms for index in frames)
        if value == level.level or total < OTHER_NUMBER_MS and total * 2 < level.length_ms:
            continue
        instead = level.level not in shown
        book.add(LOOK, "level-label", "The level number on screen reads %d %s, answered as %s.%s"
                 % (value, "during this level" if instead else "for %s s of this level"
                    % seconds(total), level.name(),
                    "" if instead else " Are these two levels?"),
                 screen.times[frames[0]], screen.times[frames[-1]], says=(level.level, value))


def _check_named(level: LevelAnswer, frames: Sequence[int], screen: Screen, book: Book) -> None:
    """With one or two levels no place of the number can be learned. A "Level 7" that stands
    alone at the top of the screen for most of the level still tells the number."""
    named: Dict[int, List[int]] = defaultdict(list)
    for index in frames:
        value = _named_on(screen, index)
        if value is not None:
            named[value].append(index)
    if len(named) != 1 or level.level is None or level.level in named:
        return
    value, shown = next(iter(named.items()))
    if len(shown) >= NAMED_SHARE * len(frames):
        book.add(LOOK, "level-label", 'The screen reads "Level %d" during this level, answered '
                 "as %s." % (value, level.name()), screen.times[shown[0]],
                 screen.times[shown[-1]], says=(level.level, value))


def _named_on(screen: Screen, index: int, lowest: float = HUD_TOP, with_short: bool = True
              ) -> Optional[int]:
    """The number of the only text like "Level 7" on a frame, when it stands at the top."""
    texts = [text for text in screen.frames[index].texts
             if level_named(text.s, with_short) is not None]
    return level_named(texts[0].s) if len(texts) == 1 and texts[0].y < lowest else None


def _check_named_between(game: str, levels: Sequence[LevelAnswer], gaps: Sequence[Gap],
                         screen: Screen, book: Book) -> bool:
    """A place that names a level after every level names the one just played (a win screen) or
    the next one (the button on the home screen). When it always names another one, all numbers
    are wrong by the same amount."""
    seen: Dict[Point, Dict[int, Set[int]]] = {}
    for gap in gaps:
        if gap.before is None or gap.before.game != game or gap.before.level is None:
            continue
        for (place, value), ms in _named_places(gap.parts, screen).items():
            if ms >= BRIDGE_MS / 2:
                known = next((one for one in seen if is_near(one, place)), place)
                seen.setdefault(known, defaultdict(set))[value - gap.before.level].add(gap.start)
    for found in seen.values():
        shift, where = max(found.items(), key=lambda one: len(one[1]))
        others = sum(len(starts) for starts in found.values()) - len(where)
        if shift not in (0, 1) and len(where) >= SHIFTED and len(where) > others:
            _ask_shift(game, levels, shift if shift < 0 else shift - 1,
                       'The texts "Level ..." between the levels%s fit numbers', book)
            return True
    return False


def _named_places(parts: Sequence[Part], screen: Screen) -> Dict[Tuple[Point, int], int]:
    """Every "Level 7" in some stretches: its place, its number, and how long it stands there."""
    found: Dict[Tuple[Point, int], int] = defaultdict(int)
    for index in screen.within(parts):
        for text in screen.frames[index].texts:
            value = level_named(text.s, with_short=False)
            if value is not None:
                place = next((place for place, number in found if number == value
                              and is_near(place, point_of(text))), point_of(text))
                found[place, value] += screen.frames[index].duration_ms
    return found


def _check_files(levels: Sequence[LevelAnswer], gaps: Sequence[Gap], screen: Screen, book: Book
                 ) -> None:
    """The first and last levels of a recording have no neighbour that contradicts them, but the
    text "Level 7" on the way to them or after them does."""
    pairs = list(zip([None] + list(levels), list(levels) + [None]))  # type: ignore[list-item]
    for before, after in pairs:
        if before is not None and after is not None and before.end.video == after.start.video:
            continue
        into = next((gap for gap in gaps if after is not None and gap.after is after), None)
        out = next((gap for gap in gaps if before is not None and gap.before is before), None)
        if into is not None and after is not None and after.level is not None:
            is_missed = into is out and before is not None and _check_between(
                before, after, into, screen, book)
            if not is_missed:
                _check_way_to(after, after.level, into, screen, book)
        if out is not None and before is not None and before.result in ("fail", "quit"):
            _check_next_named(before, out, levels, gaps, screen, book)


def _check_next_named(lost: LevelAnswer, gap: Gap, levels: Sequence[LevelAnswer],
                      gaps: Sequence[Gap], screen: Screen, book: Book) -> None:
    """After a lost level the same number is next. The next one stands there alone, or where it
    stood after the other levels: then the level was won."""
    if lost.level is None or any(one.kind == "win-text" and one.text.startswith(
            lost.name() + " is") for one in book.findings):
        return                         # its texts were asked already (check_edges.py)
    following, video = lost.level + 1, lost.end.video
    if gap.after is not None and (gap.after.start.video, gap.after.level) == (video, following):
        return                         # it names the first level of another game
    parts = [(start, min(end, screen.end_of(video))) for start, end in gap.parts
             if start < screen.end_of(video)]
    shown = _alone(parts, screen).get(following)
    if not shown:
        usual: Dict[Point, int] = Counter(
            place for one in gaps if one.before in levels and one.before is not lost
            for place, value in _named_places(one.parts, screen)
            if one.before is not None and one.before.level == value - 1)
        shown = next(((parts[0][0], parts[-1][1]) for (place, value), ms in _named_places(
            parts, screen).items() if value == following and ms >= NAMED_MS and sum(
                count for other, count in usual.items() if is_near(other, place)) >= SHIFTED), None)
    if shown:
        book.add(LOOK, "win-text", '%s is answered as "%s", but after it the screen reads "Level '
                 '%d". Was it won?' % (lost.name(), lost.result, following), *shown,
                 says=(lost.level, lost.result))


def _check_between(before: LevelAnswer, after: LevelAnswer, gap: Gap, screen: Screen, book: Book
                   ) -> bool:
    """Between two recordings the numbers may jump, unless the text names one in between."""
    if before.level is None or after.level is None:
        return False
    for number, shown in sorted(_alone(gap.parts, screen).items()):
        if before.level < number < after.level:
            book.add(LOOK, "level-missed", 'The screen reads "Level %d" between %s and %s, but no '
                     "such level is answered. Was it played?" % (
                         number, before.name(), after.name()), *shown, says=(number,),
                     together=TOGETHER)
            return True
    return False


def _check_way_to(level: LevelAnswer, answered: int, gap: Gap, screen: Screen, book: Book) -> None:
    """The last "Level 7" just before the first level of a game in a recording, unless it is a
    text of the game that was played before."""
    shown = _alone([(max(start, level.start_ms - JUST_BEFORE_MS), end)
                    for start, end in gap.parts], screen)
    last = max(shown, key=lambda number: shown[number][1], default=answered)
    other = gap.before if gap.before is not None and gap.before.game != level.game else None
    if last != answered and not (other and other.level is not None
                                 and last - other.level in (0, 1)):
        book.add(LOOK, "level-label", 'Just before %s starts the screen reads "Level %d". Are the '
                 "numbers right from here on?" % (level.name(), last), shown[last][1],
                 level.start_ms, says=(answered, last))


def _alone(parts: Sequence[Part], screen: Screen) -> Dict[int, Part]:
    """The numbers that stand on screen for a while in the only text like "Level 7", with their
    first and last moment."""
    frames: Dict[int, List[int]] = defaultdict(list)
    for index in screen.within(parts):
        value = _named_on(screen, index, 1.0, with_short=False)
        if value is not None:
            frames[value].append(index)
    return {value: (screen.times[shown[0]], screen.times[shown[-1]])
            for value, shown in frames.items()
            if sum(screen.frames[index].duration_ms for index in shown) >= NAMED_MS}


# --- Levels that are not answered ---------------------------------------------------------------

def _check_missed(gaps: Sequence[Gap], labels: Sequence[LevelLabel], screen: Screen, book: Book
                  ) -> List[Part]:
    """The level number stands on screen where no level is answered. Before a level its own
    number may be up already, and after it the old one still. A lone "Level 7" at the top of the
    screen counts too, wherever the answered levels have their number, when it stays."""
    asked = []
    for gap in gaps:
        around = [level.level for level in (gap.before, gap.after) if level is not None]
        learned: Dict[int, int] = {}
        named: Dict[int, int] = {}
        for index in screen.within(gap.parts):
            for label in labels:
                value = label.read(screen.frames[index])
                if value is not None and value not in around:
                    learned[index] = value
            alone = _named_on(screen, index)
            if alone is not None and alone not in around:
                named[index] = alone
        for read, least in ((learned, MISSED_LEVEL_MS), (named, NAMED_LEVEL_MS)):
            for value in sorted(set(read.values())):
                for first, last in screen.runs(sorted(read), lambda one: read[one] == value):
                    if last - first >= least and not (read is named and any(
                            one in learned for one in screen.between(first, last))):
                        asked.append((first, last))
                        book.add(LOOK, "level-missed", "The level number on screen reads %d, but "
                                 "no such level is answered here. Was it played?" % value, first,
                                 last, says=(value,), together=TOGETHER)
    return asked


def _check_hidden(answers: Answers, gaps: Sequence[Gap], asked: Sequence[Part], screen: Screen,
                  book: Book) -> List[Part]:
    """What stands on screen during most levels of a game also stands there for long where no
    level is answered. Right after a level it stays a while, also behind an ad."""
    marks = screen.word_marks()
    found: List[Part] = []
    everywhere = _in_most_gaps(gaps, screen)
    for game in sorted(set(level.game for level in answers.levels)):
        levels = [level for level in answers.levels if level.game == game]
        play = _always_there(levels, answers, screen) - everywhere
        for gap in gaps if play else ():
            frames = screen.within(gap.parts)
            shown = [index for index in frames
                     if len(marks[index] & play) >= HUD_SHARE * len(play)]
            other = sorted(set(frames) - set(shown))
            for start, end in screen.runs(shown, lambda index: True):
                away = [sum(screen.frames[index].duration_ms for index in other
                            if (screen.times[index] < start) == is_before)
                        for level, is_before in ((gap.before, True), (gap.after, False)) if level]
                stays = min(away, default=AWAY_MS) < AWAY_MS
                if end - start < (AFTER_LEVEL_MS if stays else HIDDEN_MS) or any(
                        one < end and start < two for one, two in list(asked) + found):
                    continue
                found.append((start, end))
                book.add(LOOK, "level-missed", "The texts that stand on screen during the levels%s "
                         "stand there for %s s where no level is answered. Was a level played?" % (
                             " of " + game if game else "", seconds(end - start)), start, end,
                         together=TOGETHER)
    return found


def _in_most_gaps(gaps: Sequence[Gap], screen: Screen) -> Set[Mark]:
    """The words that also stand on screen for half of the time between most levels: the name of
    a currency, the mark of a recording program. They do not tell the play from a menu."""
    counts: Dict[Mark, int] = Counter()
    long_gaps = 0
    for gap in gaps:
        length = sum(end - start for start, end in gap.parts)
        if length < HIDDEN_MS:
            continue
        long_gaps += 1
        stood: Dict[Mark, int] = Counter()
        for index in screen.within(gap.parts):
            for mark in screen.word_marks()[index]:
                stood[mark] += screen.frames[index].duration_ms
        counts.update(mark for mark, ms in stood.items() if ms * 2 >= length)
    return set(mark for mark, count in counts.items() if count * 2 > long_gaps)


def _always_there(levels: Sequence[LevelAnswer], answers: Answers, screen: Screen) -> Set[Mark]:
    """The words that stand on screen for most of the play in most of these levels."""
    marks = screen.word_marks()
    counts: Dict[Mark, int] = Counter()
    for level in levels:
        frames = screen.within(play_parts(level, answers))
        seen = Counter(mark for index in frames for mark in marks[index])
        counts.update(mark for mark, times in seen.items() if times >= HUD_SHARE * len(frames))
    return set(mark for mark, count in counts.items() if count >= HUD_SHARE * len(levels))


@dataclass
class Falling:
    """A number that falls by one, again and again."""
    point: Point
    value: int
    start: int
    seen: int                          # when it was last read
    changed: int = 0                   # when it fell last
    falls: int = 0


def _check_falling(gaps: Sequence[Gap], asked: Sequence[Part], screen: Screen, book: Book
                   ) -> List[Part]:
    """A counter of moves runs down where no level is answered. A number that falls every second
    is a clock."""
    found = []
    for gap in gaps:
        for one in _falling_numbers(screen.within(gap.parts), screen):
            took = (one.changed - one.start) / 1000.0
            if abs(took - one.falls) <= CLOCK_SLIP * one.falls or any(
                    start < one.changed and one.start < end for start, end in list(asked) + found):
                continue
            found.append((one.start, one.changed))
            book.add(LOOK, "level-missed", "A number falls from %d to %d one by one, like the "
                     "moves of a level, where no level is answered. Was a level played?" % (
                         one.value + one.falls, one.value), one.start, one.changed,
                     together=TOGETHER)
    return found


def _falling_numbers(frames: Sequence[int], screen: Screen) -> List[Falling]:
    found: List[Falling] = []
    running: List[Falling] = []
    for index in frames:
        at = screen.times[index]
        running = [one for one in running if at - one.seen <= FALL_MS]
        for text in screen.frames[index].texts:
            if not text.s.strip().isdecimal() or int(text.s) > MOST_MOVES:
                continue
            value, point = int(text.s), point_of(text)
            one = next((one for one in running if is_near(one.point, point)
                        and one.value - value in (0, 1)), None)
            if one is None:
                running.append(Falling(point, value, at, at))
                continue
            if value < one.value:
                one.falls, one.value, one.changed = one.falls + 1, value, at
                if one.falls == FALLS:
                    found.append(one)
            one.seen = at
    return found


def _check_play_without_levels(answers: Answers, screen: Screen, book: Book) -> None:
    """A game is answered as played without levels, but it names its levels. "Lv. 3" is not
    enough: heroes and buildings have such levels too."""
    for game in sorted(set(one.game for one in answers.breaks if one.what == PLAY)):
        parts = [part for one in answers.breaks if one.what == PLAY and one.game == game
                 for part in free_of(one, answers.ads)]
        named = {index: value for index in screen.within(sorted(parts))
                 for value in [_named_on(screen, index, with_short=False)] if value is not None}
        runs = screen.runs(sorted(named), lambda index: True)
        if any(end - start >= NAMED_LEVEL_MS for start, end in runs):
            numbers = sorted(set(named.values()))
            book.add(LOOK, "play-with-levels", 'A game%s is answered as played without levels, but '
                     'the screen reads "Level %s" in it. Does it have levels?' % (
                         ' ("%s")' % game if game else "", " and ".join(
                             "%d" % value for value in sorted({numbers[0], numbers[-1]}))),
                     runs[0][0], runs[0][1], about=game)
