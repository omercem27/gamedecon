"""Balances, moves and clocks of the answers against the numbers on screen.

The place of a counter is learned from the answered values that are read there again and again.
Then the text can say two things about a value. It *contradicts* it when the place shows another
number: that is a question of its own. Or it merely does not show it, because small digits are
often not read and some balances are not on screen at that moment; that is no reason to doubt a
balance while the sums run through it to the next one that can be read. What is left is one
question per counter, with all pictures together.
"""
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from .answers import Answers, CurrencyAnswer, LevelAnswer, MoneyAnswer
from .check_sums import AGAIN, won_before_first
from .findings import LOOK, Book, checksum, number, seconds
from .signs import (BRIDGE_MS, CERTAIN, STEADY_MS, Area, Claim, Mark, Reading, Screen, balance_of,
                    clock_of, find_value, is_phone_text, number_of, numbers_at, places_of,
                    play_parts, point_of, readings, shows_value, words_around)

NEAR_MS = 2500               # a balance is looked for this close to its time
OTHER_MS = 1000              # another number that stood this long contradicts the answer
HELD_MS = 3000               # a balance that stood this long and is in no answer
MOST_MISSED = 3              # questions about missed changes of one currency
SMALL = 10                   # single digits are often not read, and stand everywhere
THREEFOLD = 3                # a balance does not jump by more than this between two answers
SENTENCE = 3                 # so many words around a number are a message, not a counter
MESSAGE = 2                  # ... or so many that stood around several balances

START_MS = 6000              # the place of a counter is learned this long after a start
END_MS = 6000                # ... and around an end
AFTER_END_MS = 4000          # the counter is looked at this long after the last move
ENDS_LATE_MS = 2000          # a level that ends this long after its last move
LATE_MS = 1000               # a value that stands this long after the end is the last one
SAME_PLACE = 0.5             # a counter's place shows this share of its answered values
LAYOUTS = 3                  # so many different places a counter of one game can have
MOVES_MISSED = 2             # this many moves may be unread at once
CLOCK_SLACK = 2              # seconds
SHORTENED = re.compile(r"\d\s?[KMBTkmbt]\b")


def check_values(answers: Answers, screen: Screen, book: Book) -> None:
    for currency in answers.currencies:
        check_balance(currency, answers, screen, book)
    for game in sorted(set(level.game for level in answers.levels)):
        levels = [level for level in answers.levels if level.game == game and level.sure]
        for counter in (Counter("moves", "moves_start", "moves_left", number_of, 0, game),
                        Counter("timer", "timer_start", "timer_left", clock_of, CLOCK_SLACK,
                                game)):
            check_counter(counter, levels, answers, screen, book)


# --- Balances ---------------------------------------------------------------------------------

@dataclass
class State:
    """A balance from one change to the next."""
    value: float
    at: int                            # session ms at which it is answered
    until: int                         # when the next change comes
    what: str
    sure: bool
    joined: bool = True                # it is what the state before left


def balance_states(currency: CurrencyAnswer, changes: Sequence[MoneyAnswer], end: int
                   ) -> List[State]:
    """Every balance the answers say was there, in order."""
    states = []
    first, last = currency.first, currency.last
    if first is not None:
        later = [change.at.session_ms for change in changes
                 if change.at.session_ms > first.at.session_ms]
        states.append(State(first.value, first.at.session_ms, min(later + [end]),
                            "the first balance", first.sure and currency.sure))
    if changes and (first is None or first.at.session_ms > changes[0].at.session_ms):
        at = changes[0].at.session_ms
        states.append(State(changes[0].before, max(0, at - NEAR_MS), at,
                            "the balance before the first change", changes[0].sure))
    for change, following in zip(changes, list(changes[1:]) + [None]):  # type: ignore[list-item]
        states.append(State(change.after, change.at.session_ms,
                            following.at.session_ms if following else end,
                            "the balance after the change", change.sure and currency.sure))
    if last is not None:
        states.append(State(last.value, last.at.session_ms, end, "the last balance",
                            last.sure and currency.sure))
    states.sort(key=lambda state: state.at)
    before = {(change.at.session_ms, change.after): change.before for change in changes}
    for state, following in zip(states, states[1:]):
        came_from = before.get((following.at, following.value), following.value)
        following.joined = state.value in (came_from, following.value)
    return states


def check_balance(currency: CurrencyAnswer, answers: Answers, screen: Screen, book: Book) -> None:
    changes = [change for change in answers.money if change.currency == currency.name]
    states = balance_states(currency, changes, screen.times[-1] + 1)
    _check_first(currency, answers, screen, book)
    if not states:
        return
    claims = [Claim(state.value, state.at, state.at - NEAR_MS, state.at + NEAR_MS)
              for state in states]
    places = places_of(screen, claims)
    others = _foreign_numbers(currency, answers, states, claims, places, screen)
    stands = [bool(places) and _stands(state, places, screen) for state in states]
    read = [stood or bool(find_value(screen, claim, places))
            for stood, claim in zip(stands, claims)]
    asked: Set[float] = set()
    unread = []
    for order, state in enumerate(states):
        if read[order] or not state.sure:
            continue
        # Without a text that always stands beside the counter, the balances before and after
        # must have been read at the same place.
        between = 0 < order < len(states) - 1 and stands[order - 1] and stands[order + 1]
        instead = [one for one in others if one.order == order
                   and (one.sure_ms if not between else one.ms) >= OTHER_MS]
        if instead:
            asked.add(instead[0].value)
            book.add(LOOK, "value-differs", '"%s": %s is answered as %s, but the text at its '
                     "place reads %s for %s s." % (
                         currency.name, state.what, number(state.value),
                         number(instead[0].value), seconds(instead[0].ms)),
                     state.at, about=currency.name, says=(state.value, instead[0].value),
                     moments=(state.at, max(state.at, instead[0].start)))
        elif not _is_confirmed(order, states, read, changes):
            unread.append((state.what, state.value, state.at))
    _ask_unread('"%s"' % currency.name, currency.name, unread, book)
    if places and currency.sure:
        for change, following in zip(changes, list(changes[1:]) + [None]):  # type: ignore
            _check_time(change, following, places, screen, book)
    if changes or states[0].value == states[-1].value:   # else check_sums asks for them all
        _check_missed_changes(currency.name, [
            one for one in others if not (read[one.order] and _is_step(one, states))], asked, book)


def _check_time(change: MoneyAnswer, following: Optional[MoneyAnswer], places: Area,
                screen: Screen, book: Book) -> None:
    """The new balance is read, but only some time after the change is said to stand still. A
    payment inside a level is entered when the player pays, so there it is no wonder."""
    at = change.at.session_ms
    if not change.sure or change.why in ("continue", "booster", "in_level_spend") \
            or _is_told(change, places, screen):
        return
    until = following.at.session_ms if following else screen.times[-1] + 1
    shown = next((screen.times[index] for index in screen.between(at, until)
                  if change.after in numbers_at(screen, places, index, balance_of)), None)
    if shown is not None:
        book.add(LOOK, "change-early", 'The change of "%s" from %s to %s is answered at %s s, but '
                 "the text shows the new balance only from %s on. When does it stand still "
                 "first?" % (change.currency, number(change.before), number(change.after),
                             seconds(change.at.ms), book.when(shown, change.at.video)), at, shown,
                 about=change.currency, says=(change.before, change.after))


def _is_told(change: MoneyAnswer, places: Area, screen: Screen) -> bool:
    """True when the new balance is on screen at the time of a change, on some screens elsewhere
    than usual, or when the counter is not there and a message tells the amount ("+500")."""
    at = change.at.session_ms
    if find_value(screen, Claim(change.after, at, at - NEAR_MS, at + NEAR_MS), places) \
            or change.after >= SMALL and _is_on_screen(change.after, screen.between(
                at - OTHER_MS, at + OTHER_MS), screen):
        return True
    near = screen.between(at, at + OTHER_MS)
    return change.delta >= SMALL and not any(
        value != change.delta for index in near
        for value in numbers_at(screen, places, index, balance_of)) and any(
        text.s.strip().startswith("+") and shows_value(text.s, change.delta)
        for index in near for text in screen.frames[index].texts)


def _is_on_screen(value: float, frames: Sequence[int], screen: Screen) -> bool:
    """True when a text of nothing but this number stands anywhere on these frames, or the
    number as a part of a whole ("28/50")."""
    return any(shows_value(text.s.partition("/")[0], value) and not words_around(text.s)
               for index in frames for text in screen.frames[index].texts)


def _stands(state: State, places: Area, screen: Screen) -> bool:
    """True when a balance is read at its usual place at any time until the next change: a
    payment inside a level shows only when the counter is back."""
    return any(state.value in numbers_at(screen, places, index, balance_of)
               for index in screen.between(state.at - NEAR_MS, state.until + NEAR_MS))


def _is_confirmed(order: int, states: Sequence[State], read: Sequence[bool],
                  changes: Sequence[MoneyAnswer]) -> bool:
    """True for an unread balance that must be right, because the sums run through it from one
    that is read to another one; or that follows from the next one, which is read, by a change
    as there are many (each win pays one star)."""
    before = after = False
    for index in range(order, 0, -1):
        if not states[index].joined:
            break
        before = before or read[index - 1]
    for index in range(order + 1, len(states)):
        if not states[index].joined:
            break
        after = after or read[index]
    if before and after:
        return True
    following = order + 1 < len(states) and read[order + 1] and states[order + 1].joined
    amount = round(states[order + 1].value - states[order].value, 6) if following else 0
    return bool(amount) and sum(change.delta == amount for change in changes) >= AGAIN


@dataclass
class Foreign:
    """A number that stood where a balance stands, between two answered changes, and is in no
    answer."""
    order: int                         # position of the balance in the answered states
    value: float
    start: int                         # session ms
    end: int
    ms: int                            # how long it stood there in all
    sure_ms: int                       # ... with a text beside it that belongs to the counter
    is_told: bool                      # by a message, not by the counter


def _foreign_numbers(currency: CurrencyAnswer, answers: Answers, states: Sequence[State],
                     claims: Sequence[Claim], places: Area, screen: Screen) -> List[Foreign]:
    """Numbers that are in no answer, at the place of a balance or in a message that tells it
    ("New balance: 1250"). Other screens show other numbers at that place: the words around the
    number and its size must fit, and the answered balance must not stand elsewhere."""
    messages = _messages_of(claims, screen)
    if not places and not messages:
        return []
    known = set(state.value for state in states) | set(
        change.before for change in answers.money if change.currency == currency.name)
    elsewhere = set(value for change in answers.money for value in (change.before, change.after)) \
        | set(balance.value for other in answers.currencies
              for balance in (other.first, other.last) if balance is not None)
    in_ads = set(index for ad in answers.ads for index in screen.between(ad.start_ms, ad.end_ms))
    around, wordings = _beside_counter(known, [
        index for index in range(len(screen.frames)) if index not in in_ads], places, screen)
    runs: List[Foreign] = []
    order = 0
    for index, frame in enumerate(screen.frames):
        at = screen.times[index]
        while order + 1 < len(states) and states[order + 1].at <= at:
            order += 1
        balance = states[order].value
        told = [balance_of(text.s) for text in frame.texts if words_around(text.s) in messages]
        # A message can lie over an ad; other numbers in an ad are its own.
        there = [text for text in frame.texts if index not in in_ads and point_of(text) in places
                 and not is_phone_text(text) and balance_of(text.s) is not None]
        value = told[0] if told else balance_of(there[0].s) \
            if there and words_around(there[0].s) in wordings else None
        if value is None or value in known | elsewhere or value < SMALL <= max(known) \
                or not balance / THREEFOLD <= value <= balance * THREEFOLD \
                or any(balance_of(text.s) in known for text in there) \
                or balance >= SMALL and _is_on_screen(balance, [index], screen):
            continue
        is_sure = bool(told) or any(mark in around and not mark[0].endswith(number(value))
                                    for mark in screen.marks[index])
        end = at + frame.duration_ms
        if not runs or (runs[-1].order, runs[-1].value) != (order, value) \
                or at - runs[-1].end > BRIDGE_MS:
            runs.append(Foreign(order, value, at, end, 0, 0, bool(told)))
        runs[-1].ms += end - (runs[-1].end if runs[-1].ms else at)
        runs[-1].sure_ms += frame.duration_ms if is_sure else 0
        runs[-1].end = end
    return _added_up(runs)


def _beside_counter(known: Set[float], frames: Sequence[int], places: Area, screen: Screen
                    ) -> Tuple[Set[Mark], Set[str]]:
    """The texts that stand on screen with the answered balances, and the words around them."""
    beside: Dict[Mark, Set[float]] = defaultdict(set)
    worded: Dict[str, Set[float]] = defaultdict(set)
    for index in frames if places else ():
        values: Set[float] = set()
        for text in screen.frames[index].texts:
            value = balance_of(text.s) if point_of(text) in places else None
            if value is not None and value in known and not is_phone_text(text):
                values.add(value)
                worded[words_around(text.s)].add(value)
        for mark in screen.marks[index] if values else ():
            beside[mark] |= values

    def is_no_chance(values: Set[float]) -> bool:
        """One small number alone may be the same by chance: ten coins, ten moves."""
        return len(values) > 1 or max(values, default=0) >= CERTAIN

    return (set(mark for mark, values in beside.items() if is_no_chance(values)),
            set(words for words, values in worded.items() if is_no_chance(values)))


def _added_up(runs: Sequence[Foreign]) -> List[Foreign]:
    """One entry per number and answered balance. A value of one frame is a misread digit or a
    counter that rolls."""
    found: Dict[Tuple[int, float], Foreign] = {}
    for run in runs:
        if run.end - run.start < STEADY_MS:
            continue
        one = found.setdefault((run.order, run.value), run)
        if one is not run:
            one.end, one.ms, one.sure_ms = run.end, one.ms + run.ms, one.sure_ms + run.sure_ms
    return list(found.values())


def _is_step(one: Foreign, states: Sequence[State]) -> bool:
    """True for a number that a message tells late, on the way from one balance to the next: two
    rewards that were counted up together."""
    now = states[one.order].value
    before = next((state.value for state in reversed(states[:one.order])
                   if state.value != now), now)
    return one.is_told and min(before, now) < one.value < max(before, now)


def _messages_of(claims: Sequence[Claim], screen: Screen) -> Set[str]:
    """The words of messages that told several different answered balances."""
    told: Dict[str, Set[float]] = defaultdict(set)
    for claim in claims:
        if claim.value < CERTAIN:
            continue
        for index in screen.between(claim.start, claim.end + 1):
            for text in screen.frames[index].texts:
                if len(re.findall(r"[^\W\d_]{2,}", text.s)) >= MESSAGE \
                        and balance_of(text.s) == claim.value:
                    told[words_around(text.s)].add(claim.value)
    return set(words for words, values in told.items() if len(values) >= AGAIN)


def _check_missed_changes(name: str, others: Sequence[Foreign], asked: Set[float], book: Book
                          ) -> None:
    """A balance that stood on screen for a while and is in no answer: a change was missed."""
    for one in others:
        if one.value in asked or one.ms < HELD_MS or one.sure_ms < OTHER_MS \
                or len(asked) >= MOST_MISSED:
            continue
        asked.add(one.value)
        book.add(LOOK, "balance-not-answered", 'The place of "%s" reads %s for %s s, a balance '
                 "that is in no answer. Was a change missed?" % (
                     name, number(one.value), seconds(one.ms)), one.start, one.end,
                 about=name, says=(one.value,))


def _check_first(currency: CurrencyAnswer, answers: Answers, screen: Screen, book: Book) -> None:
    """A first balance taken after a level was won misses what that level paid, sure or not. A
    balance that is only told in messages, or stands on a screen that was not opened before, is
    no such case."""
    level, first = won_before_first(currency, answers), currency.first
    if level is None or first is None:
        return
    at = first.at.session_ms
    frames = [index for index in screen.between(at - NEAR_MS, at + NEAR_MS)
              if any(shows_value(text.s, first.value) for text in screen.frames[index].texts)]
    texts = [text.s for index in frames for text in screen.frames[index].texts
             if shows_value(text.s, first.value)]
    if texts and all(len(re.findall(r"[^\W\d_]{2,}", text)) >= SENTENCE for text in texts):
        return
    marks = set().union(*(screen.marks[index] for index in frames))
    if marks and not any(marks & screen.marks[index]
                         for index in screen.between(0, level.end_ms)):
        return
    book.add(LOOK, "first-balance-late", 'The first balance of "%s" (%s) is from %s s, after '
             "%s was won. What was it when the recording began? A 0 is often not read as "
             "text, or the counter is hidden: look at the picture." % (
                 currency.name, number(first.value), seconds(first.at.ms), level.name()),
             level.start_ms, min(level.start_ms + 5000, level.end_ms), about=currency.name,
             says=(first.value,))


def shortened_currencies(answers: Answers, screen: Screen) -> Set[str]:
    """The currencies whose balance is shown with a letter for its size (1.14K)."""
    found = set()
    for currency in answers.currencies:
        changes = [change for change in answers.money if change.currency == currency.name]
        shortened = exact = 0
        for state in balance_states(currency, changes, screen.times[-1] + 1):
            texts = [text.s for index in screen.between(state.at - NEAR_MS, state.at + NEAR_MS)
                     for text in screen.frames[index].texts
                     if state.value >= 1000 and shows_value(text.s, state.value)]
            letters = any(SHORTENED.search(text) for text in texts)
            shortened += letters
            exact += bool(texts) and not letters
        if shortened > exact:
            found.add(currency.name)
    return found


def _ask_unread(name: str, about: str, unread: Sequence[Tuple[str, float, int]], book: Book
                ) -> None:
    """One question per recording file about all values of a counter that the text lacks."""
    by_video: Dict[str, List[Tuple[str, float, int]]] = {}
    for one in unread:
        by_video.setdefault(book.place(one[2])[0], []).append(one)
    for found in by_video.values():
        book.add(LOOK, "value-not-read", "%s: %s in the read text, and nothing else confirms %s "
                 "(small digits are often not read). Compare with the pictures: %s." % (
                     name[0].upper() + name[1:],
                     "an answered value is not" if len(found) == 1 else
                     "%d answered values are not" % len(found),
                     "it" if len(found) == 1 else "them",
                     "; ".join("%s = %s (%s s)" % (what, number(value), seconds(book.place(at)[1]))
                               for what, value, at in found)), found[0][2], about=about,
                 says=(found[0][1],) if len(found) == 1 else ("%d values" % len(found), checksum(
                     # Neither times nor level numbers: correcting those asks nothing new.
                     sorted("%s %s" % (what.partition(" of ")[0], number(value))
                            for what, value, _ in found))),
                 moments=[at for _, _, at in found], is_joint=len(found) > 1)


# --- Moves and clocks ---------------------------------------------------------------------------

@dataclass
class Counter:
    """The moves or the clock of one game."""
    name: str
    first_key: str
    last_key: str
    read: Callable[[str], Optional[float]]
    slack: int
    game: str


@dataclass
class Answered:
    """The first or last value of a counter in one level."""
    level: LevelAnswer
    is_first: bool
    claim: Claim
    what: str


def answered_values(counter: Counter, levels: Sequence[LevelAnswer]) -> List[Answered]:
    found = []
    for level in levels:
        first, last = getattr(level, counter.first_key), getattr(level, counter.last_key)
        if first is not None:
            found.append(Answered(level, True, Claim(
                first, level.start_ms, level.start_ms - 1000, level.start_ms + START_MS,
                counter.slack), "%s of %s" % (counter.first_key, level.name())))
        if last is not None:
            found.append(Answered(level, False, Claim(
                last, level.end_ms, level.end_ms - END_MS, level.end_ms + END_MS,
                counter.slack), "%s of %s" % (counter.last_key, level.name())))
    return found


def check_counter(counter: Counter, levels: Sequence[LevelAnswer], answers: Answers,
                  screen: Screen, book: Book) -> None:
    """The first value of a level must be the first one its counter shows, whenever that appears,
    and the last value the last one."""
    left = answered_values(counter, levels)
    both = [(getattr(level, counter.first_key), getattr(level, counter.last_key))
            for level in levels]
    grown = [last > first for first, last in both if first is not None and last is not None]
    sign = -1 if sum(grown) * 2 > len(grown) else 1                      # this game counts up
    unread = []
    # A game can have its counter elsewhere in some levels: those are tried by themselves.
    for _ in range(LAYOUTS):
        places = places_of(screen, [one.claim for one in left], SAME_PLACE)
        if not places:
            break
        silent = []
        for one in left:
            shown = readings(screen, places, screen.within(play_parts(one.level, answers)),
                             counter.read)
            if not shown:
                silent.append(one)
                continue
            if one.is_first:
                other, is_read = _against_first(one, shown[0], sign)
            else:
                after = readings(screen, places, _frames_after(one.level, answers, screen),
                                 counter.read)
                other, is_read = _against_last(one, shown[-1], after, sign)
                if counter.name == "moves" and other is None:
                    _check_last_move(one, shown, answers, book)
            if other is not None:
                _ask_other(counter, one, other, book)
            elif not is_read:
                unread.append(one)
        left = silent
    # Too few values to learn a place: a number of two digits near its time will be the one.
    unread += [one for one in left
               if one.claim.value < SMALL or not find_value(screen, one.claim)]
    _ask_unread("the %s%s" % (counter.name, " of " + counter.game if counter.game else ""),
                counter.name + " " + counter.game,
                [(one.what, one.claim.value, one.claim.at) for one in
                 sorted(unread, key=lambda one: one.claim.at)], book)


def _check_last_move(one: Answered, shown: Sequence[Reading], answers: Answers, book: Book
                     ) -> None:
    """The counter fell to its last value well before the answered end: the level ended with that
    move. A booster can end a level without a move."""
    level, fell = one.level, len(shown)
    while fell and shown[fell - 1].value == one.claim.value:
        fell -= 1
    if not 0 < fell < len(shown) or level.result not in ("win", "fail"):
        return
    at = shown[fell].start
    if level.end_ms - at < ENDS_LATE_MS or any(
            at <= use.at.session_ms <= level.end_ms for use in answers.booster_uses):
        return
    book.add(LOOK, "end-after-last-move", "The moves of %s change for the last time at %s, %s s "
             "before its answered end. A level ends with its last move: did it end there?" % (
                 level.name(), book.when(at, level.end.video), seconds(level.end_ms - at)), at,
             level.end_ms, says=(one.claim.value,),
             together="Levels end seconds after the moves changed for the last time. A level ends "
                      "with its last move: did they end there?")


Verdict = Tuple[Optional[Reading], bool]   # the reading that contradicts a value; is it read?


def _against_first(one: Answered, first: Reading, sign: int) -> Verdict:
    """The counter only runs down (or up), and by no more than the time that passed until it was
    read for the first time."""
    gone = sign * (one.claim.value - first.value)
    elapsed = (first.start - one.level.start_ms) / 1000.0
    if not -one.claim.slack <= gone <= elapsed + one.claim.slack:
        return first, False
    # A clock that is read late has run on since the start.
    return None, gone <= (elapsed if one.claim.slack else 0) + one.claim.slack


def _against_last(one: Answered, last: Reading, after: Sequence[Reading], sign: int) -> Verdict:
    """What stands still right after the last move is the value that was left. When it was not
    read, the last reading of the level is at most a few moves away from it."""
    end, slack = one.level.end_ms, one.claim.slack
    if after and after[0].value == one.claim.value and after[0].start <= end + LATE_MS:
        return None, True
    if after and after[0].start <= end + LATE_MS and after[0].end - end >= LATE_MS:
        is_same = abs(after[0].value - one.claim.value) <= slack
        return None if is_same else after[0], is_same
    gone = sign * (last.value - one.claim.value)
    unseen = max(0, end - last.end) / 1000.0
    if not -slack <= gone <= unseen + max(slack, MOVES_MISSED):
        return last, False
    return None, gone <= slack


def _frames_after(level: LevelAnswer, answers: Answers, screen: Screen) -> Sequence[int]:
    """The first moments after a level, up to the next one or an ad."""
    spans = list(answers.levels) + list(answers.ads)
    return screen.between(level.end_ms, min([level.end_ms + AFTER_END_MS] + [
        span.start_ms for span in spans if span.start_ms >= level.end_ms]))


def _ask_other(counter: Counter, one: Answered, other: Reading, book: Book) -> None:
    which = "first" if one.is_first else "last"
    book.add(LOOK, "value-differs", "%s is answered as %s, but its counter reads %s %s, at %s s."
             % (one.what, number(one.claim.value), number(other.value), which,
                seconds(book.place(other.start)[1])), one.claim.at,
             about=counter.name + " " + which, says=(one.claim.value, other.value),
             moments=(one.claim.at, other.start))
