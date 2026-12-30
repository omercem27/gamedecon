"""gamedecon compare: two independent answers of the same recording, entry by entry.

Two agents rarely make the same mistake, so a place where they differ is a place worth a look.
Entries are matched by time, never by their position in the list: one level missed by one side
must not shift all the others. What differs is asked as a question with the command that shows
the place, the most important first. Nobody is right by default.
"""
import os
from collections import Counter
from typing import Callable, Dict, List, Optional, Sequence, Tuple, TypeVar, Union

from .answers import (PLAY, Answers, Balance, BoardAnswer, BreakAnswer, CurrencyAnswer, LevelAnswer,
                      MoneyAnswer, Span, ThingAnswer, UseAnswer, free_of, load_answers, play_ms)
from .data import load_scan
from .findings import LOOK, Book, Finding, finding_lines, number, seconds
from .model import ScanData

EDGE_SLIP_MS = 1500          # starts and ends this close are the same
PLAY_SLIP_MS = 3000          # play time inside the same start and end (missed interruptions)
CHANGE_SLIP_MS = 5000        # two notes of one balance change
USE_SLIP_MS = 3000           # two notes of one booster use
CLOCK_SLIP = 2               # seconds read from a running clock
SAME_ENTRY = 0.3             # share of the shorter entry that must overlap

# The parts of the result, in order of importance.
GROUPS = (("levels", "Levels: which, in what order, with what result"),
          ("ads", "Ads"),
          ("money", "Balances and changes"),
          ("times", "Starts, ends and play time"),
          ("details", "Boards, moves, clocks, boosters and blockers"))

Entry = TypeVar("Entry", bound=Span)


def compare(out_dir: str, first_path: str, second_path: str) -> int:
    """Print every difference between two answers files; 0 when they agree."""
    scan = load_scan(os.path.join(out_dir, "ocr.jsonl"))
    first, second = load_answers(first_path, scan), load_answers(second_path, scan)
    found = differences(scan, first, second, out_dir)
    total = sum(len(findings) for findings in found.values())
    if not total:
        print("The two answers agree.")
        return 0
    print("%d difference(s) between A = %s and B = %s. Look at each place and correct the file "
          "that is wrong; either may be." % (total, first_path, second_path))
    for key, title in GROUPS:
        if found[key]:
            print("\n%s (%d)" % (title, len(found[key])))
            print("\n".join(finding_lines(found[key], out_dir)))
    return 1


def differences(scan: ScanData, first: Answers, second: Answers, out_dir: str
                ) -> Dict[str, List[Finding]]:
    """The differences per part of GROUPS."""
    books = {key: Book(out_dir, scan) for key, _ in GROUPS}
    names = _currency_names(first, second)
    pairs, only_first, only_second = match(first.levels, second.levels)
    for level, side in [(one, "A") for one in only_first] + [(one, "B") for one in only_second]:
        books["levels"].add(LOOK, "only-one-level", "Only %s has %s here (%s, %s s long)." % (
            side, level.name(), level.result, seconds(level.length_ms)), level.start_ms,
                            level.end_ms, says=(side, level.level))
    played, _, _ = match(_play_breaks(first), _play_breaks(second))
    games = _game_names(pairs + played)  # type: ignore[operator]
    for one, other in pairs:
        _compare_level(one, other, games, names, books)
        _compare_times(one, other, first, second, books["times"])
        _compare_details(one, other, books["details"])
    _compare_games_played(played, games, books["levels"])
    _compare_play_breaks(first, second, books["times"])
    _compare_ads(first, second, books["ads"], books["times"])
    _compare_currencies(first, second, names, books["money"])
    same_level = {one.index: other.index for one, other in pairs}
    _compare_changes(first, second, names, same_level, books["money"])
    _compare_uses(first, second, same_level, books["details"])
    for kind, ours, theirs in (("booster", first.boosters, second.boosters),
                               ("blocker", first.blockers, second.blockers)):
        _compare_things(kind, ours, theirs, books["details"])
    return {key: book.finish() for key, book in books.items()}


def match(first: Sequence[Entry], second: Sequence[Entry]
          ) -> Tuple[List[Tuple[Entry, Entry]], List[Entry], List[Entry]]:
    """(pairs, only in the first, only in the second), matched by the time they share."""
    shared = []
    for i, one in enumerate(first):
        for j, other in enumerate(second):
            overlap = one.overlap_ms(other)
            shorter = min(one.length_ms, other.length_ms)
            if overlap > 0 and overlap >= SAME_ENTRY * shorter or one.start_ms == other.start_ms:
                shared.append((overlap, -i, -j))
    pairs: Dict[int, int] = {}
    for _, i, j in sorted(shared, reverse=True):
        if -i not in pairs and -j not in pairs.values():
            pairs[-i] = -j
    taken = set(pairs.values())
    return ([(first[i], second[j]) for i, j in sorted(pairs.items())],
            [one for i, one in enumerate(first) if i not in pairs],
            [other for j, other in enumerate(second) if j not in taken])


# --- Levels ---------------------------------------------------------------------------------

Named = Union[LevelAnswer, BreakAnswer]


def _game_names(pairs: Sequence[Tuple[Named, Named]]) -> Dict[str, str]:
    """What B calls each game of A: people shorten names, that is no difference."""
    votes: Dict[str, Counter] = {}
    for one, other in pairs:
        votes.setdefault(one.game, Counter())[other.game] += 1
    return {game: found.most_common(1)[0][0] for game, found in votes.items()}


def _compare_level(one: LevelAnswer, other: LevelAnswer, games: Dict[str, str],
                   names: Dict[str, str], books: Dict[str, Book]) -> None:
    def differ(kind: str, what: str, a: object, b: object, start: int, end: int = -1,
               group: str = "levels") -> None:
        books[group].add(LOOK, kind, "%s at %s s: %s is %s in A and %s in B." % (
            one.name(), seconds(one.start.ms), what, a, b), start, end, says=(str(a), str(b)))

    if games[one.game] != other.game:
        differ("game", "the game", '"%s"' % one.game, '"%s"' % other.game, one.start_ms,
               one.start_ms + 2000)
    if (one.level, one.label if one.level is None else "") \
            != (other.level, other.label if other.level is None else ""):
        differ("level-number", "the number", one.level if one.level is not None else one.label,
               other.level if other.level is not None else other.label, one.start_ms,
               one.start_ms + 3000)
    if one.result != other.result:
        differ("result", "the result", one.result, other.result, min(one.end_ms, other.end_ms),
               max(one.end_ms, other.end_ms) + 5000)
    if one.difficulty.lower() != other.difficulty.lower() and one.difficulty and other.difficulty:
        differ("difficulty", "the difficulty", one.difficulty, other.difficulty, one.start_ms,
               one.start_ms + 3000, "details")
    rewards = {names.get(name, name): value for name, value in other.reward.items()}
    for name in sorted(set(one.reward) | set(rewards)):
        a, b = one.reward.get(name), rewards.get(name)
        if (a or 0) != (b or 0):
            differ("reward", 'the reward in "%s"' % name, _shown(a), _shown(b),
                   min(one.end_ms, other.end_ms), max(one.end_ms, other.end_ms) + 5000, "money")


def _shown(value: Optional[float]) -> str:
    return "not given" if value is None else number(value)


def _compare_times(one: LevelAnswer, other: LevelAnswer, first: Answers, second: Answers,
                   book: Book) -> None:
    if not _compare_edges("level", one.name(), one, other, book):
        played = play_ms(one, first), play_ms(other, second)
        if abs(played[0] - played[1]) > PLAY_SLIP_MS:
            book.add(LOOK, "play-time", "%s has the same start and end in both, but %s s of play "
                     "in A and %s s in B: an ad or a break inside it differs." % (
                         one.name(), seconds(played[0]), seconds(played[1])), one.start_ms,
                     one.end_ms)
    if one.result_at and other.result_at:
        _compare_moment("result", "the result of " + one.name(), one.result_at.session_ms,
                        other.result_at.session_ms, book)


def _compare_edges(kind: str, name: str, one: Span, other: Span, book: Book) -> bool:
    """Starts and ends. Returns True when something differs."""
    starts = _compare_moment(kind + "-start", "the start of " + name, one.start_ms,
                             other.start_ms, book)
    return _compare_moment(kind + "-end", "the end of " + name, one.end_ms, other.end_ms,
                           book) or starts


def _compare_moment(kind: str, name: str, a: int, b: int, book: Book) -> bool:
    if abs(a - b) <= EDGE_SLIP_MS:
        return False
    book.add(LOOK, kind, "%s is %s s in A and %s s in B." % (
        name[0].upper() + name[1:], seconds(book.place(a)[1]), seconds(book.place(b)[1])),
             min(a, b), max(a, b), says=("a" if a < b else "b",))
    return True


def _compare_details(one: LevelAnswer, other: LevelAnswer, book: Book) -> None:
    """Moves, clocks and boards. What only one side gives is said too, as it is worth copying
    once it is confirmed."""
    for key, name, slip, at in (
            ("moves_start", "the moves at the start", 0, one.start_ms),
            ("moves_left", "the moves left", 0, one.end_ms),
            ("timer_start", "the clock at the start", CLOCK_SLIP, one.start_ms),
            ("timer_left", "the clock at the end", CLOCK_SLIP, one.end_ms)):
        a, b = getattr(one, key), getattr(other, key)
        if a is None and b is None or a is not None and b is not None and abs(a - b) <= slip:
            continue
        book.add(LOOK, key.replace("_", "-"), "%s: %s is %s in A and %s in B." % (
            one.name(), name, _shown(a), _shown(b)), at, at + 1000, says=(a, b))
    if one.continues != other.continues:
        book.add(LOOK, "continues", "%s has %d continue(s) in A and %d in B." % (
            one.name(), one.continues, other.continues), one.start_ms,
                 max(one.end_ms, other.end_ms), says=(one.continues, other.continues))
    if one.board is not None and other.board is not None:
        _compare_boards(one.name(), one.board, other.board, book)
    elif one.board is not other.board:
        board = one.board or other.board
        assert board is not None
        book.add(LOOK, "board", "Only %s has the board of %s (%s)." % (
            "A" if one.board else "B", one.name(), _size(board)), board.at.session_ms,
                 moments=(board.at.session_ms,))


def _size(board: BoardAnswer) -> str:
    return "no grid" if board.cols is None or board.rows is None else "%d x %d" % (
        board.cols, board.rows)


def _compare_boards(name: str, a_board: BoardAnswer, b_board: BoardAnswer, book: Book) -> None:
    parts = [("size", _size(a_board), _size(b_board))]
    for key in ("missing", "colors", "objects", "empty"):
        a, b = getattr(a_board, key), getattr(b_board, key)
        if a is not None and b is not None:
            parts.append((key, str(a), str(b)))
    if a_board.blockers_counted and b_board.blockers_counted:
        # Both looked: a blocker that one of them does not name was not there for it.
        ours, theirs = ({key.lower(): (key, count) for key, count in board.blockers.items()}
                        for board in (a_board, b_board))
        for key in sorted(set(ours) | set(theirs)):
            shown = (ours.get(key) or theirs[key])[0]
            parts.append((shown, str(ours.get(key, (key, 0))[1]),
                          str(theirs.get(key, (key, 0))[1])))
    elif a_board.blockers_counted != b_board.blockers_counted:
        parts.append(("blockers", *("counted" if board.blockers_counted else "not counted"
                                    for board in (a_board, b_board))))
    odd = ["%s %s and %s" % part for part in parts if part[1] != part[2]]
    if odd:
        book.add(LOOK, "board", "The board of %s differs (A and B): %s." % (
            name, "; ".join(odd)), a_board.at.session_ms, says=odd,
                 moments=(a_board.at.session_ms, b_board.at.session_ms))


# --- Playing without levels -------------------------------------------------------------------

def _play_breaks(answers: Answers) -> List[BreakAnswer]:
    return [pause for pause in answers.breaks if pause.what == PLAY]


def _compare_games_played(pairs: Sequence[Tuple[BreakAnswer, BreakAnswer]],
                          games: Dict[str, str], book: Book) -> None:
    for one, other in pairs:
        if games[one.game] != other.game:
            book.add(LOOK, "game", 'The game played at %s s is "%s" in A and "%s" in B.' % (
                seconds(one.start.ms), one.game, other.game), one.start_ms, one.start_ms + 2000,
                     says=(one.game, other.game))


def _compare_play_breaks(first: Answers, second: Answers, book: Book) -> None:
    """The time in which a game without levels is played, wherever a stretch of it is cut."""
    totals = []
    asked = False
    for side, ours, theirs in (("A", first, second), ("B", second, first)):
        total = 0
        for pause in _play_breaks(ours):
            total += sum(end - start for start, end in free_of(pause, ours.ads))
            for start, end in free_of(pause, list(ours.ads) + list(_play_breaks(theirs))):
                if end - start > EDGE_SLIP_MS:
                    asked = True
                    book.add(LOOK, "only-one-play", 'Only %s says that a game without levels%s is '
                             "played here, for %s s." % (
                                 side, " (%s)" % pause.game if pause.game else "",
                                 seconds(end - start)), start, end, about=pause.game,
                             says=(side,))
        totals.append(total)
    if not asked and abs(totals[0] - totals[1]) > PLAY_SLIP_MS:
        start = min(pause.start_ms for pause in _play_breaks(first) + _play_breaks(second))
        book.add(LOOK, "play-time", "Games without levels are played for %s s in A and %s s in "
                 "B." % tuple(map(seconds, totals)), start, about=PLAY,
                 says=tuple(map(seconds, totals)))


# --- Ads --------------------------------------------------------------------------------------

def _compare_ads(first: Answers, second: Answers, book: Book, times: Book) -> None:
    pairs, only_first, only_second = match(first.ads, second.ads)
    for ad, side, others in [(one, "A", second.ads) for one in only_first] \
            + [(one, "B", first.ads) for one in only_second]:
        inside = next((other for other in others
                       if ad.overlap_ms(other) >= SAME_ENTRY * max(1, ad.length_ms)), None)
        if inside:
            book.add(LOOK, "ad-divided", "%s has an ad of its own at %s-%s s; in %s it is a part "
                     "of the ad %s-%s s. When the game or a menu shows in between, they are "
                     "two." % (
                         side, seconds(ad.start.ms), seconds(ad.end.ms),
                         "B" if side == "A" else "A", seconds(inside.start.ms),
                         seconds(inside.end.ms)), inside.start_ms, inside.end_ms)
        else:
            book.add(LOOK, "only-one-ad", "Only %s has an ad at %s-%s s." % (
                side, seconds(ad.start.ms), seconds(ad.end.ms)), ad.start_ms, ad.end_ms)
    divided = set(id(other) for ad in only_first + only_second
                  for other in list(first.ads) + list(second.ads)
                  if other is not ad and ad.overlap_ms(other) > 0)
    for one, other in pairs:
        if id(one) not in divided and id(other) not in divided:
            _compare_edges("ad", "the ad at %s s" % seconds(one.start.ms), one, other, times)
        if one.resumed != other.resumed:
            book.add(LOOK, "ad-resumed", 'Only %s says that the ad at %s s is the one before it '
                     "going on (resumed). Is it the same ad?" % (
                         "A" if one.resumed else "B", seconds(one.start.ms)),
                     max(0, one.start_ms - 5000), one.start_ms + 5000)
        if one.kind != other.kind and "unknown" not in (one.kind, other.kind):
            book.add(LOOK, "ad-kind", "The ad at %s s is %s in A and %s in B. What did the player "
                     "tap before it?" % (seconds(one.start.ms), one.kind, other.kind),
                     max(0, one.start_ms - 5000), one.start_ms, says=(one.kind, other.kind))


# --- Money ------------------------------------------------------------------------------------

def _currency_names(first: Answers, second: Answers) -> Dict[str, str]:
    """What A calls each currency of B: the same name, a name that begins alike, or the only
    one left with the same first or last balance."""
    left = [currency for currency in first.currencies]
    names: Dict[str, str] = {}

    def take(test: Callable[[CurrencyAnswer, CurrencyAnswer], bool]) -> None:
        for theirs in second.currencies:
            if theirs.name in names:
                continue
            same = [ours for ours in left if test(ours, theirs)]
            if len(same) == 1:
                names[theirs.name] = same[0].name
                left.remove(same[0])

    take(lambda ours, theirs: ours.name.lower() == theirs.name.lower())
    take(lambda ours, theirs: ours.name.lower().split()[0] == theirs.name.lower().split()[0])
    take(lambda ours, theirs: any(a is not None and b is not None and a.value == b.value and a.value
                                  for a, b in ((ours.first, theirs.first),
                                               (ours.last, theirs.last))))
    return names


def _compare_currencies(first: Answers, second: Answers, names: Dict[str, str],
                        book: Book) -> None:
    theirs = {names.get(currency.name, currency.name): currency
              for currency in second.currencies}
    ours = {currency.name: currency for currency in first.currencies}
    for name in [currency.name for currency in first.currencies] \
            + [name for name in theirs if name not in ours]:
        a, b = ours.get(name), theirs.get(name)
        if a is None or b is None:
            balance = (a or b).first or (a or b).last  # type: ignore[union-attr]
            at = balance.at.session_ms if balance else 0
            book.add(LOOK, "only-one-currency", 'Only %s has the currency "%s".' % (
                "A" if a else "B", name), at, about=name, moments=(at,))
            continue
        for which, x, y in (("first", a.first, b.first), ("last", a.last, b.last)):
            _compare_balance(name, which, x, y, book)


def _compare_balance(name: str, which: str, a: Optional[Balance], b: Optional[Balance],
                     book: Book) -> None:
    if (a.value if a else None) == (b.value if b else None):
        return
    known = [balance for balance in (a, b) if balance is not None]
    book.add(LOOK, "%s-balance" % which, 'The %s balance of "%s" is %s in A and %s in B.' % (
        which, name, *("%s (at %s s)" % (number(balance.value), seconds(balance.at.ms))
                       if balance else "not given" for balance in (a, b))),
             min(balance.at.session_ms for balance in known), about=name,
             says=[balance.value if balance else None for balance in (a, b)],
             moments=[balance.at.session_ms for balance in known])


def _compare_changes(first: Answers, second: Answers, names: Dict[str, str],
                     same_level: Dict[int, int], book: Book) -> None:
    """Changes of balances, by currency and time. A currency that only one side has, or whose
    changes only one side wrote down, is asked once."""
    for currency in first.currencies:
        ours = [change for change in first.money if change.currency == currency.name]
        theirs = [change for change in second.money
                  if names.get(change.currency, change.currency) == currency.name]
        if bool(ours) != bool(theirs):
            some = ours or theirs
            book.add(LOOK, "only-one-money", 'Only %s has changes of "%s" (%d).' % (
                "A" if ours else "B", currency.name, len(some)), some[0].at.session_ms,
                     some[-1].at.session_ms, about=currency.name)
            continue
        free = list(theirs)
        for change in ours:
            near = [other for other in free
                    if abs(other.at.session_ms - change.at.session_ms) <= CHANGE_SLIP_MS]
            other = min(near, default=None, key=lambda one: (
                one.after != change.after,
                abs(one.at.session_ms - change.at.session_ms)))
            if other is None:
                _only_one_change("A", change, currency.name, book)
                continue
            free.remove(other)
            odd = []
            if (change.before, change.after) != (other.before, other.after):
                odd.append("%s to %s in A and %s to %s in B" % tuple(number(value) for value in (
                    change.before, change.after, other.before, other.after)))
            if change.why != other.why:
                odd.append('"%s" in A and "%s" in B' % (change.why, other.why))
            if (same_level.get(change.level, -1) if change.level is not None else None) \
                    != other.level:
                odd.append("of %s in A and of %s in B" % (_level_name(first, change.level),
                                                          _level_name(second, other.level)))
            if odd:
                book.add(LOOK, "change", 'The change of "%s" at %s s is %s.' % (
                    currency.name, seconds(change.at.ms), ", and ".join(odd)),
                         change.at.session_ms, about=currency.name, says=odd)
        for other in free:
            _only_one_change("B", other, currency.name, book)


def _level_name(answers: Answers, index: Optional[int]) -> str:
    return "no level" if index is None else "%s (%s s)" % next(
        (level.name(), seconds(level.start.ms)) for level in answers.levels
        if level.index == index)


def _only_one_change(side: str, change: MoneyAnswer, name: str, book: Book) -> None:
    book.add(LOOK, "only-one-change", 'Only %s has a change of "%s" from %s to %s here.' % (
        side, name, number(change.before), number(change.after)), change.at.session_ms,
             about=name, says=(change.before, change.after))


# --- Boosters and blockers --------------------------------------------------------------------

def _compare_uses(first: Answers, second: Answers, same_level: Dict[int, int], book: Book
                  ) -> None:
    free = list(second.booster_uses)
    for use in first.booster_uses:
        same = min((other for other in free if other.name.lower() == use.name.lower()
                    and abs(other.at.session_ms - use.at.session_ms) <= USE_SLIP_MS),
                   default=None, key=lambda other: abs(other.at.session_ms - use.at.session_ms))
        if same is None:
            _only_one_use("A", use, book)
            continue
        free.remove(same)
        odd = []
        if (same_level.get(use.level, -1) if use.level is not None else None) != same.level:
            odd.append("in %s in A and in %s in B" % (_level_name(first, use.level),
                                                      _level_name(second, same.level)))
        ends = [one.until.session_ms if one.until else None for one in (use, same)]
        if (ends[0] is None) != (ends[1] is None) or ends[0] is not None \
                and abs(ends[0] - ends[1]) > USE_SLIP_MS:  # type: ignore[operator]
            odd.append("%s in A and %s in B" % tuple(
                "used once" if end is None else "running until %s s" % seconds(book.place(end)[1])
                for end in ends))
        if odd:
            book.add(LOOK, "use", 'The "%s" at %s s is %s.' % (
                use.name, seconds(use.at.ms), ", and ".join(odd)), use.at.session_ms,
                     about=use.name, says=odd)
    for other in free:
        _only_one_use("B", other, book)


def _only_one_use(side: str, use: UseAnswer, book: Book) -> None:
    book.add(LOOK, "only-one-use", 'Only %s has a use of "%s" here.' % (side, use.name),
             use.at.session_ms, about=use.name, says=(side,))


def _compare_things(kind: str, first: Sequence[ThingAnswer], second: Sequence[ThingAnswer],
                    book: Book) -> None:
    """The lists of boosters or blockers, by name, with the first level of each."""
    ours, theirs = ({thing.name.lower(): thing for thing in things} for things in (first, second))
    for key in list(ours) + [key for key in theirs if key not in ours]:
        a, b = ours.get(key), theirs.get(key)
        one = a or b
        assert one is not None
        at = next((thing.first_seen.session_ms for thing in (a, b)
                   if thing is not None and thing.first_seen is not None), 0)
        if a is None or b is None:
            book.add(LOOK, "only-one-" + kind, 'Only %s has the %s "%s". Does %s call it '
                     "something else?" % ("A" if a else "B", kind, one.name, "B" if a else "A"),
                     at, about=one.name, moments=(at,))
        elif (a.first_level, a.or_earlier) != (b.first_level, b.or_earlier):
            book.add(LOOK, "first-level", 'The first level of "%s" is %s in A and %s in B.' % (
                one.name, _first_level(a), _first_level(b)), at, about=one.name,
                     says=(_first_level(a), _first_level(b)), moments=(at,))


def _first_level(thing: ThingAnswer) -> str:
    shown = "not given" if thing.first_level is None else "%d" % thing.first_level
    return shown + (" or earlier" if thing.or_earlier else "")
