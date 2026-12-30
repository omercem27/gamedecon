"""Starts and ends of levels against what always stands on screen while they are played.

A break that reaches into the play makes a level shorter, and nothing in the answers says so.
But the texts that stand there during the whole level (its number, its goals) then stand there
before the answered start or after the answered end as well. Pieces go on falling after the last
move, so a level is compared with the other levels of its game. In the same way the texts that
follow every win tell when a level was won that is answered otherwise, or ends too late.
"""
from collections import Counter
from statistics import median
from typing import Dict, Iterable, List, Sequence, Set

from .answers import Answers, LevelAnswer, Span, free_of
from .findings import LOOK, Book, seconds
from .signs import BRIDGE_MS, Mark, Part, Screen, hud_of, play_parts

HUD_READ = 0.9               # a sign of the play is read on this share of it
PLAY_SHARE = 0.6             # so many of these signs on one frame: the level is on screen
BEFORE_MS = 3000             # the level is on screen this much longer than usual before it
AFTER_MS = 6000              # ... or between its last move and its result
ALONE_MS = 10000             # ... or this long, with too few levels to compare
COMPARED = 2                 # other levels needed to know what is usual
RESULT_MS = 3000             # the first texts of a result screen
REWARD_MS = 15000            # ... and what comes after a logo: rewards, the way home
WIN_SHARE = 0.6              # a text of the win screen follows this share of the wins
LEAST_WINS = 3
INSIDE_MS = 2000             # texts of the win screen this long before the answered end


def check_edges(answers: Answers, screen: Screen, book: Book) -> List[Part]:
    """Returns the stretches outside levels that are asked."""
    asked: List[Part] = []
    for game in sorted(set(level.game for level in answers.levels)):
        levels = [level for level in answers.levels if level.game == game]
        follow = {level.index: _texts_after(level, RESULT_MS, answers, screen)
                  for level in levels}
        signs = _win_signs(levels, follow, screen)
        asked += _check_play_outside(levels, signs, answers, screen, book)
        _check_win_texts(levels, follow, signs, answers, screen, book)
    return asked


def level_hud(level: LevelAnswer, answers: Answers, screen: Screen) -> Set[Mark]:
    """What always stands on screen during a level; empty when nothing does reliably."""
    parts = play_parts(level, answers)
    hud = hud_of(screen, parts)
    frames = screen.within(parts)
    present = sum(bool(screen.marks[index] & hud) for index in frames)
    # A stretch that is no play lowers the share itself, so the longest gap is not counted.
    gaps = screen.runs(frames, lambda index: not screen.marks[index] & hud)
    longest = max(gaps, key=lambda part: part[1] - part[0], default=(0, 0))
    counted = len(frames) - sum(longest[0] <= screen.times[index] < longest[1]
                                for index in frames)
    return hud if counted and present >= HUD_READ * counted else set()


def _check_play_outside(levels: Sequence[LevelAnswer], signs: Set[Mark], answers: Answers,
                        screen: Screen, book: Book) -> List[Part]:
    """The level is on screen well before its answered start, or long between its answered end
    and its result."""
    spans = list(answers.levels) + list(answers.ads)
    early: Dict[int, int] = {}
    late: Dict[int, int] = {}
    for level in levels:
        hud = level_hud(level, answers, screen)
        if not hud:
            continue
        before = max([0] + [one.end_ms for one in spans if one is not level
                            and one.end_ms <= level.start_ms])
        after = min([screen.times[-1] + 1] + [one.start_ms for one in spans if one is not level
                                              and one.start_ms >= level.end_ms])
        early[level.index] = _reach(reversed(screen.between(before, level.start_ms)),
                                    level.start_ms, hud, screen)
        # A lost or left level stays on screen behind the question what to do now, and a won one
        # behind its result: only the time up to the result counts.
        result = level.result_at.session_ms if level.result_at else next(
            (screen.times[index] for index in screen.between(level.end_ms, after)
             if screen.marks[index] & signs), None)
        if level.result == "win" and result is not None:
            late[level.index] = _reach(screen.between(level.end_ms, min(after, result)),
                                       level.end_ms, hud, screen)
    asked = []
    for level in levels:
        if _is_unusual(early, level.index, BEFORE_MS):
            ms = early[level.index]
            asked.append((level.start_ms - ms, level.start_ms))
            book.add(LOOK, "level-start", "What always stands on screen during %s is there for "
                     "%s s before its answered start at %s s. Was its board visible earlier?" % (
                         level.name(), seconds(ms), seconds(level.start.ms)),
                     level.start_ms - ms, level.start_ms)
        if _is_unusual(late, level.index, AFTER_MS):
            ms = late[level.index]
            asked.append((level.end_ms, level.end_ms + ms))
            book.add(LOOK, "level-end", "What always stands on screen during %s is there for %s s "
                     "after its answered end at %s s. Did the play go on?" % (
                         level.name(), seconds(ms), seconds(level.end.ms)), level.end_ms,
                     level.end_ms + ms)
    return asked


def _reach(frames: Iterable[int], edge: int, hud: Set[Mark], screen: Screen) -> int:
    """How long the signs of a level's play go on beyond its edge, frame by frame."""
    reached = 0
    for index in frames:
        start = screen.times[index]
        end = start + screen.frames[index].duration_ms
        away = max(edge - start, end - edge)
        if away - reached > BRIDGE_MS + screen.frames[index].duration_ms:
            break
        if len(screen.marks[index] & hud) >= PLAY_SHARE * len(hud):
            reached = away
    return reached


def _is_unusual(reached: Dict[int, int], index: int, more_ms: int) -> bool:
    if index not in reached:
        return False
    others = [ms for other, ms in reached.items() if other != index]
    usual = median(others) + more_ms if len(others) >= COMPARED else ALONE_MS
    return reached[index] > usual


def _win_signs(levels: Sequence[LevelAnswer], follow: Dict[int, Set[Mark]], screen: Screen
               ) -> Set[Mark]:
    """The texts that follow most wins and do not stand there during the play as well."""
    wins = [level for level in levels if level.result == "win"]
    counts = Counter(mark for level in wins for mark in follow[level.index])
    signs = set(mark for mark, count in counts.items()
                if count >= max(LEAST_WINS, WIN_SHARE * len(wins)))
    for level in levels:
        for index in screen.between(level.start_ms, (level.start_ms + level.end_ms) // 2):
            signs -= screen.marks[index]
    return signs


def _check_win_texts(levels: Sequence[LevelAnswer], first: Dict[int, Set[Mark]],
                     signs: Set[Mark], answers: Answers, screen: Screen, book: Book) -> None:
    """The texts that follow every win, after a level that is not answered as won, or already
    inside a level."""
    later = {level.index: _texts_after(level, REWARD_MS, answers, screen) for level in levels}
    all_signs = signs | _win_signs(levels, later, screen)
    lost = [level for level in levels if level.result in ("fail", "quit")]
    # The way home is the same after a loss: of the later texts only those that are never on
    # screen at another time tell of a win, and one alone may be a coincidence.
    only_wins = all_signs - _texts_at_other_times(levels, answers, screen) if lost else set()
    for level in lost:
        others = [one for one in lost if one is not level]
        seen = first[level.index] & signs - set().union(*(first[one.index] for one in others))
        if not seen:
            seen = later[level.index] & only_wins - set().union(
                *(later[one.index] for one in others))
            seen = seen if len(seen) > 1 else set()
        if seen:
            at = _result_ms(level)
            book.add(LOOK, "win-text", '%s is answered as "%s", but after it the screen shows '
                     "what it shows after the wins. Was it won?" % (
                         level.name(), level.result), at,
                     min(at + REWARD_MS, max(at + RESULT_MS, _last_seen(seen, at, screen))),
                     says=(level.level, level.result))
    for level in levels:
        if level.result != "win":
            continue
        shown = screen.runs(screen.within(play_parts(level, answers)),
                            lambda index: bool(screen.marks[index] & all_signs))
        if shown and level.end_ms - shown[-1][1] <= BRIDGE_MS \
                and shown[-1][1] - shown[-1][0] >= INSIDE_MS:
            start = shown[-1][0]
            book.add(LOOK, "level-end", "What the screen shows after the other wins stands there "
                     "%s s before %s ends at %s s. Did it end earlier?" % (
                         seconds(level.end_ms - start), level.name(), seconds(level.end.ms)),
                     start, level.end_ms)


def _last_seen(marks: Set[Mark], start: int, screen: Screen) -> int:
    return max((screen.times[index] for index in screen.between(start, start + REWARD_MS)
                if screen.marks[index] & marks), default=start)


def _texts_at_other_times(levels: Sequence[LevelAnswer], answers: Answers, screen: Screen
                          ) -> Set[Mark]:
    """The texts on screen neither in an ad nor soon after one of these levels."""
    left = free_of(Span(screen.frames[0].ref(), screen.frames[-1].ref()), answers.ads)
    for level in levels:
        at = _result_ms(level)
        left = [part for start, end in left for part in (
            (start, min(end, at)), (max(start, at + REWARD_MS), end)) if part[1] > part[0]]
    return set().union(*(screen.marks[index] for index in screen.within(left)))


def _result_ms(level: LevelAnswer) -> int:
    return level.result_at.session_ms if level.result_at else level.end_ms


def _texts_after(level: LevelAnswer, length_ms: int, answers: Answers, screen: Screen
                 ) -> Set[Mark]:
    """The texts of the first moments after a level's result, without those of an ad."""
    start = _result_ms(level)
    end = min([start + length_ms] + [span.start_ms for span in list(answers.ads)
                                     + list(answers.levels) if span.start_ms > start])
    return set().union(*(screen.marks[index] for index in screen.between(start, end)
                         if not any(ad.start_ms <= screen.times[index] < ad.end_ms
                                    for ad in answers.ads)))
