"""The part of `check` that needs no screen: do the answers agree with each other?

Times that exclude each other, balances that do not add up, level numbers that jump. What cannot
be true in any game is "wrong", because it cannot be settled; everything else is a question.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Collection, Dict, List, Optional, Sequence, Tuple, Union

from .answers import (PLAY, Answers, AdAnswer, Balance, BreakAnswer, CurrencyAnswer, LevelAnswer,
                      MoneyAnswer, Span, ThingAnswer, UseAnswer)
from .findings import LOOK, WRONG, Book, Said, checksum, number, seconds
from .model import ScanData

SLIP_MS = 1000               # times of two entries may disagree by this much
BREAK_SLIP_MS = 2000
UNEXPLAINED_MS = 10000       # shorter stretches that nobody explained are not worth a question
AD_GAP_MS = 4000             # ... but directly before or after an ad they are often a part of it
OUTSIDE_MS = 2000            # something "in" a level may lie this far outside it
SAME_MOMENT_MS = 2000        # a balance read this close to a change may show either side of it
CLOCK_SLIP_S = 5             # a level's clock may lose this much more than the level lasted
# Breaks that cannot go on while a level begins or ends (a popup may lie over the board).
NOT_PLAY = ("menu", "shop", "result", "loading", "other_app")
SAME_REWARD = 5              # this many equal rewards make a different one worth a look
AGAIN = 3                    # what happens this often is the way of the game
MOST_NAMED = 9
IN_LEVEL_SPENDING = ("continue", "in_level_spend")
PAID_BY_LEVEL = ("level_reward", "ad_reward")
RESUMED_MS = 180000          # an ad that goes on begins this soon after the one before it


def check_sums(answers: Answers, scan: ScanData, book: Book,
               rounded: Collection[str] = ()) -> None:
    """`rounded` = the currencies whose balance the game shortens (1.14K): their sums fit only
    as far as the digits on screen go."""
    check_overlaps(answers, book)
    check_unexplained(answers, scan, book)
    check_resumed(answers, book)
    check_level_facts(answers, scan, book)
    check_counters(answers, book)
    for currency in answers.currencies:
        check_money(currency, answers, currency.name in rounded, book)
    check_level_payments(answers, book)
    check_uses(answers, book)
    check_first_levels(answers, book)
    check_numbers(answers, book)


# --- Times ----------------------------------------------------------------------------------

def _name(span: Span) -> str:
    if isinstance(span, LevelAnswer):
        return span.name()
    if isinstance(span, BreakAnswer):
        return 'the break "%s"' % span.what
    return "the ad" if isinstance(span, AdAnswer) else "the entry"


def _times(span: Span, video: str = "") -> str:
    """The times of an entry; with its recording when that is not `video`, which was named."""
    other = " of " + span.start.video if video and span.start.video != video else ""
    return "%s-%s s%s" % (seconds(span.start.ms), seconds(span.end.ms), other)


def _both(first: Span, second: Span) -> str:
    return "%s (%s) and %s (%s)" % (_name(first), _times(first), _name(second), _times(second))


def check_overlaps(answers: Answers, book: Book) -> None:
    """Entries that cannot be true at the same time. A level that was left for another game and
    went on later holds the entries of that game."""
    for kind, spans in (("levels-overlap", answers.levels), ("ads-overlap", answers.ads),
                        ("breaks-overlap", answers.breaks)):
        for first, second in _overlapping(list(spans), SLIP_MS):
            if isinstance(first, LevelAnswer) and isinstance(second, LevelAnswer) \
                    and (_is_inside(first, second) or _is_inside(second, first)):
                continue
            book.add(WRONG, kind, "%s overlap. Only one of them can be on screen: correct the "
                     "times." % _both(first, second), second.start_ms,
                     min(first.end_ms, second.end_ms))
    for ad in answers.ads:
        for pause in answers.breaks:
            if ad.overlap_ms(pause) > SLIP_MS:
                book.add(WRONG, "ad-in-break", "%s overlap. A break is what is neither play nor "
                         "an ad: correct the times." % _both(ad, pause),
                         max(ad.start_ms, pause.start_ms), min(ad.end_ms, pause.end_ms))
    for level in answers.levels:
        for ad in answers.ads:
            _check_edges(level, ad, SLIP_MS, "an ad", book)
        for pause in answers.breaks:
            if pause.what == PLAY and level.overlap_ms(pause) > SLIP_MS \
                    and not _is_inside(pause, level):
                book.add(WRONG, "play-in-level", "%s overlap. A break \"play\" is the playing of "
                         "a game without levels: take it out, correct the times, or, when another "
                         "game was played before this level went on, name it in \"game\"."
                         % _both(level, pause), max(level.start_ms, pause.start_ms),
                         min(level.end_ms, pause.end_ms))
            if pause.what in NOT_PLAY:
                _check_edges(level, pause, BREAK_SLIP_MS, 'a break "%s"' % pause.what, book)


def _is_inside(entry: Union[LevelAnswer, BreakAnswer], level: LevelAnswer) -> bool:
    """True when an entry of another game lies completely inside a level."""
    return entry.game != level.game and (bool(entry.game) or isinstance(entry, LevelAnswer)) \
        and level.start_ms <= entry.start_ms and entry.end_ms <= level.end_ms


def _level_at(at: int, level: LevelAnswer, answers: Answers) -> Optional[LevelAnswer]:
    """The other level that was played at a moment; not one that holds this level or the moment
    in the time of the other game."""
    there = [other for other in answers.levels if other is not level
             and other.start_ms <= at <= other.end_ms and not _is_inside(level, other)]
    return min(there, key=lambda other: other.length_ms, default=None)


def _overlapping(spans: List[Span], slip: int) -> List[Tuple[Span, Span]]:
    spans.sort(key=lambda span: span.start_ms)
    found = []
    for index, first in enumerate(spans):
        for second in spans[index + 1:]:
            if second.start_ms >= first.end_ms:
                break
            if first.overlap_ms(second) > slip:
                found.append((first, second))
    return found


def _check_edges(level: LevelAnswer, other: Span, slip: int, what: str, book: Book) -> None:
    """A level begins with a visible board and ends with a piece: never during an ad. Only a try
    that was left may end in a menu, and one that was cut off by the recording anywhere."""
    for edge, moment in (("starts", level.start_ms), ("ends", level.end_ms)):
        if not other.start_ms + slip < moment < other.end_ms - slip:
            continue
        is_left = edge == "ends" and what != "an ad" and level.result in ("quit", "unfinished")
        if is_left and level.result == "unfinished":
            continue
        rule = "It starts when its board is first visible." if edge == "starts" else \
            "A level that is left ends when the player opens the menu to leave it." if is_left \
            else "It ends with the last piece or the result message, whichever comes first."
        book.add(LOOK if is_left else WRONG,
                 "level-%s-in-%s" % (edge, "ad" if what == "an ad" else "break"),
                 "%s %s at %s s, in the middle of %s (%s). %s" % (
                     level.name(), edge, seconds(moment - other.start_ms + other.start.ms),
                     what, _times(other), rule), moment)


def check_unexplained(answers: Answers, scan: ScanData, book: Book) -> None:
    """Time of the recording that no entry covers."""
    spans: List[Span] = list(answers.levels) + list(answers.ads) + list(answers.breaks)
    for video in scan.videos:
        left = [(video.offset_ms + video.start_ms, video.offset_ms + video.end_ms)]
        for span in spans:
            left = [part for start, end in left for part in
                    ((start, min(end, span.start_ms)), (max(start, span.end_ms), end))
                    if part[1] > part[0]]
        for start, end in left:
            ad = next((ad for ad in answers.ads if start == ad.end_ms or end == ad.start_ms), None)
            if ad and AD_GAP_MS <= end - start <= UNEXPLAINED_MS:
                book.add(LOOK, "gap-at-ad", "%s s directly %s the ad at %s s that nothing "
                         "explains. Does this belong to the ad?" % (
                             seconds(end - start), "before" if end == ad.start_ms else "after",
                             seconds(ad.start.ms)), start, end)
            if end - start > UNEXPLAINED_MS:
                book.add(LOOK, "unexplained", "%s s that no level, ad or break explains. What is "
                         "on screen? Add it." % seconds(end - start), start, end,
                         together="No level, ad or break explains these stretches. What is on "
                                  "screen? Add it.")


def check_resumed(answers: Answers, book: Book) -> None:
    """An ad that is said to go on needs an ad before it, with no level played in between."""
    for before, ad in zip([None] + list(answers.ads), answers.ads):  # type: ignore[list-item]
        if not ad.resumed:
            continue
        if before is None:
            reason = "there is no ad before it"
        elif ad.start_ms - before.end_ms > RESUMED_MS:
            reason = "the ad before it ended %s s earlier" % seconds(ad.start_ms - before.end_ms)
        elif any(level.start_ms >= before.end_ms and level.end_ms <= ad.start_ms
                 for level in answers.levels):
            reason = "a whole level was played after the ad before it"
        else:
            continue
        book.add(LOOK, "resumed", 'The ad at %s s is marked "resumed", the ad before it going '
                 "on, but %s. Is it a new ad?" % (seconds(ad.start.ms), reason), ad.start_ms)


def check_level_facts(answers: Answers, scan: ScanData, book: Book) -> None:
    """What the fields of one level say about each other."""
    for level in answers.levels:
        name = level.name()
        if level.result_at and level.end_ms > level.result_at.session_ms + SLIP_MS:
            book.add(WRONG, "end-after-result", "%s ends at %s s, but its result is shown at %s "
                     "s already. It ends with the last piece or the result, whichever comes "
                     "first." % (name, seconds(level.end.ms), seconds(level.result_at.ms)),
                     level.result_at.session_ms, level.end_ms)
        if level.result == "unfinished" and _goes_on(level, scan):
            book.add(LOOK, "unfinished", '%s is "unfinished", but the recording goes on for more '
                     "than 10 s after it. Was it won, lost or left (quit)?" % name, level.end_ms,
                     level.end_ms + UNEXPLAINED_MS, says=(level.level,))
        board = level.board
        if board is None:
            continue
        if not (level.start_ms - OUTSIDE_MS <= board.at.session_ms
                <= level.end_ms + OUTSIDE_MS):
            book.add(WRONG, "board-outside-level", "The board of %s was counted at %s s, outside "
                     "the level (%s)." % (name, seconds(board.at.ms), _times(level)),
                     board.at.session_ms)
        cells = (board.cols or 0) * (board.rows or 0)
        if cells and (board.missing or 0) + (board.empty or 0) > cells:
            book.add(WRONG, "board-cells", "The board of %s has %d cells, but %d missing and %d "
                     "empty ones." % (name, cells, board.missing or 0, board.empty or 0),
                     board.at.session_ms)
        for ad in answers.ads:
            if ad.start_ms + SLIP_MS < board.at.session_ms < ad.end_ms - SLIP_MS:
                book.add(WRONG, "board-in-ad", "The board of %s was counted at %s s, during an ad "
                         "(%s)." % (name, seconds(board.at.ms), _times(ad)), board.at.session_ms)


def _goes_on(level: LevelAnswer, scan: ScanData) -> bool:
    """True when the recording file (not only the session) runs on well after the level."""
    video = next(video for video in scan.videos if video.name == level.end.video)
    return level.end.ms < video.end_ms - UNEXPLAINED_MS


# --- Moves and timers -------------------------------------------------------------------------

def check_counters(answers: Answers, book: Book) -> None:
    """Moves and clocks that run the other way than in the other levels of the game."""
    for what, first_key, last_key in (("moves", "moves_start", "moves_left"),
                                      ("timer", "timer_start", "timer_left")):
        for game in sorted(set(level.game for level in answers.levels)):
            known = [(level, getattr(level, first_key), getattr(level, last_key))
                     for level in answers.levels if level.game == game]
            known = [one for one in known if one[1] is not None and one[2] is not None]
            grown = [one for one in known if one[2] > one[1]]
            if len(grown) * 2 > len(known) > 1:
                continue             # this game counts up
            for level, first, last in grown:
                if not _was_helped(level, answers):
                    book.add(LOOK, what + "-grow", "%s has %s %s at the start and %s at the end, "
                             "without a continue or a booster." % (
                                 level.name(), what, number(first), number(last)),
                             level.start_ms, level.end_ms, says=(first, last))
    for level in answers.levels:
        if level.timer_start is None or level.timer_left is None:
            continue
        used = level.timer_start - level.timer_left
        if used > level.length_ms / 1000.0 + CLOCK_SLIP_S and not _was_helped(level, answers):
            book.add(LOOK, "timer-too-fast", "The clock of %s loses %s s, but the level lasts "
                     "only %s s. Check both clock values and the level's times." % (
                         level.name(), number(used), seconds(level.length_ms)),
                     level.start_ms, level.end_ms, says=(level.timer_start, level.timer_left))


def _was_helped(level: LevelAnswer, answers: Answers) -> bool:
    """True when something in the level may have added moves or time."""
    return bool(level.continues) or any(
        use.level == level.index or runs_in(use, level) for use in answers.booster_uses) or any(
        change.level == level.index and change.why in IN_LEVEL_SPENDING + ("booster",)
        for change in answers.money)


# --- Money ------------------------------------------------------------------------------------

def coarseness(value: float) -> float:
    """What the last of three shown digits is worth: 10 for 1140 (1.14K); 0 for 1142, which is
    exact, and below 1000."""
    unit = 10 ** max(0, len("%d" % abs(value)) - 3)
    return unit if unit > 1 and value % unit == 0 else 0


def check_money(currency: CurrencyAnswer, answers: Answers, is_rounded: bool, book: Book) -> None:
    changes = [change for change in answers.money if change.currency == currency.name]
    check_balances(currency, changes, book)
    check_chain(currency, changes, is_rounded, book)
    if changes:
        check_level_money(currency, changes, answers, is_rounded, book)
    else:
        check_without_changes(currency, answers, book)
    check_even_rewards(currency, answers, book)


def won_before_first(currency: CurrencyAnswer, answers: Answers) -> Optional[LevelAnswer]:
    """The first level that was won before the first answered balance and change: what it paid
    may be missing."""
    if currency.first is None:
        return None
    at = currency.first.at.session_ms
    if any(change.at.session_ms <= at for change in answers.money
           if change.currency == currency.name):
        return None
    return next((level for level in answers.levels
                 if level.result == "win" and level.end_ms < at), None)


def check_balances(currency: CurrencyAnswer, changes: Sequence[MoneyAnswer], book: Book) -> None:
    """A currency needs its first and its last balance, or no sum can be checked."""
    if not currency.sure:
        return
    missing = [which for which, balance in (("first", currency.first), ("last", currency.last))
               if balance is None]
    if missing:
        at = changes[0 if currency.first is None else -1].at.session_ms if changes else 0
        book.add(LOOK, "balance-missing", '"%s" has no %s balance, so its changes cannot be '
                 "checked. Which values can be read first and last?" % (
                     currency.name, " and no ".join(missing)), at, about=currency.name,
                 says=missing)
    last, late = currency.last, [change for change in changes if change.sure]
    if last and late and last.at.session_ms < late[-1].at.session_ms - SAME_MOMENT_MS:
        book.add(LOOK, "last-balance-early", 'The last balance of "%s" (%s) is from %s s, but it '
                 "changes after that, to %s at %s. What is the last value that can be read?" % (
                     currency.name, number(last.value), seconds(last.at.ms), number(late[-1].after),
                     book.when(late[-1].at.session_ms, last.at.video)), last.at.session_ms,
                 about=currency.name, says=(last.value, late[-1].after),
                 moments=(last.at.session_ms, late[-1].at.session_ms))


def check_chain(currency: CurrencyAnswer, changes: Sequence[MoneyAnswer], is_rounded: bool,
                book: Book) -> None:
    """Every balance must be what the change before it left."""
    def fits(one: float, other: float) -> bool:
        return one == other or is_rounded and abs(one - other) <= max(coarseness(one),
                                                                      coarseness(other))

    for change in changes:
        if change.before == change.after and not (is_rounded and coarseness(change.after)):
            book.add(WRONG, "money-nothing", 'This change of "%s" goes from %s to %s: nothing '
                     "changed." % (currency.name, number(change.before), number(change.after)),
                     change.at.session_ms, about=currency.name, says=(change.after,))
    for one, following in zip(changes, changes[1:]):
        if not fits(one.after, following.before):
            _broken(currency, book, Balance(one.at, one.after), following.at.session_ms,
                    following.before, one.sure and following.sure)
    for balance in (currency.first, currency.last):
        if balance is None or not changes:
            continue
        # Close to a change a balance may show either side of it.
        at = balance.at.session_ms
        around = [change for change in changes
                  if abs(change.at.session_ms - at) <= SAME_MOMENT_MS]
        if any(fits(value, balance.value) for change in around
               for value in (change.before, change.after)):
            continue
        earlier = [change for change in changes if change.at.session_ms <= at]
        if earlier:
            before = earlier[-1]
            if not fits(before.after, balance.value):
                _broken(currency, book, Balance(before.at, before.after), at, balance.value,
                        before.sure and balance.sure and currency.sure)
        elif not fits(balance.value, changes[0].before):
            _broken(currency, book, balance, changes[0].at.session_ms, changes[0].before,
                    changes[0].sure and balance.sure and currency.sure)


def _broken(currency: CurrencyAnswer, book: Book, before: Balance, at: int, value: float,
            sure: bool) -> None:
    text = '"%s" is %s after %s s, but %s before the next entry at %s. A change is missing or ' \
        "a value is wrong." % (currency.name, number(before.value), seconds(before.at.ms),
                               number(value), book.when(at, before.at.video))
    start = min(before.at.session_ms, at)
    is_far = book.place(at)[0] != before.at.video
    book.add(WRONG if sure else LOOK, "money-chain", text, start, at, about=currency.name,
             says=(before.value, value),
             moments=(before.at.session_ms, at) if is_far else ())


def check_level_money(currency: CurrencyAnswer, changes: Sequence[MoneyAnswer],
                      answers: Answers, is_rounded: bool, book: Book) -> None:
    """What a level paid, once in "levels" and once in "money". The popup of a reward and the
    balance can differ in a game, so a difference is a question."""
    paid: Dict[int, List[MoneyAnswer]] = defaultdict(list)
    for change in changes:
        if change.level is not None:
            paid[change.level].append(change)
    for level in answers.levels:
        reward = level.reward.get(currency.name)
        rewards = [change for change in paid[level.index] if change.why in PAID_BY_LEVEL]
        without_ads = [change for change in rewards if change.why == "level_reward"]
        slack = sum(coarseness(change.before) + coarseness(change.after)
                    for change in rewards) if is_rounded else 0
        totals = [round(sum(change.delta for change in some), 6)
                  for some in (rewards, without_ads) if some]
        if reward is not None and totals \
                and min(abs(round(reward - total, 6)) for total in totals) > slack:
            book.add(LOOK, "reward-differs", '%s paid %s "%s" according to "levels", but %s '
                     'according to "money".' % (level.name(), number(reward), currency.name,
                                                number(totals[-1])),
                     level.end_ms, max(change.at.session_ms for change in rewards),
                     about=currency.name, says=(reward, totals[-1]))
        elif reward and not rewards and level.sure and currency.sure \
                and not _is_never_shown(level, currency, changes):
            book.add(LOOK, "reward-not-in-money", '%s paid %s "%s", but "money" has no '
                     "level_reward or ad_reward for it. When did the balance rise?" % (
                         level.name(), number(reward), currency.name),
                     level.end_ms, level.end_ms + UNEXPLAINED_MS, about=currency.name,
                     says=(reward,))
        for change in paid[level.index]:
            _check_change_place(change, level, answers, book)


def _is_never_shown(level: LevelAnswer, currency: CurrencyAnswer,
                    changes: Sequence[MoneyAnswer]) -> bool:
    """True when the balance was not seen to rise by what a level paid, because it could only be
    read before that (the recording ends, the counter is not shown again), or only later."""
    first, last = currency.first, currency.last
    shown = level.result_at.session_ms if level.result_at else level.end_ms
    if last and last.at.session_ms <= shown + SAME_MOMENT_MS:
        return not any(change.at.session_ms > level.end_ms for change in changes)
    return first is not None and first.at.session_ms >= level.end_ms \
        and not any(change.at.session_ms < first.at.session_ms for change in changes)


def _check_change_place(change: MoneyAnswer, level: LevelAnswer, answers: Answers,
                        book: Book) -> None:
    """A reward comes after its level began; in-level spending happens in its level."""
    at = change.at.session_ms
    too_early = change.why == "level_reward" and at < level.start_ms
    if not too_early and not (change.why in IN_LEVEL_SPENDING and not
                              level.start_ms - OUTSIDE_MS <= at <= level.end_ms + 2 * OUTSIDE_MS):
        return
    inside = _level_at(at, level, answers)
    book.add(WRONG if too_early or inside else LOOK, "money-outside-level",
             'The %s of %s "%s" at %s s cannot belong to %s (%s)%s. "level" is the position in '
             '"levels", from 0, not the level number%s.' % (
                 change.why, number(abs(change.delta)), change.currency, seconds(change.at.ms),
                 level.name(), _times(level),
                 "; that is the time of " + inside.name() if inside else "",
                 "" if too_early else "; a payment is entered when the player pays, not when the "
                 "balance is next visible"), at,
             about=change.currency, says=(change.delta, level.level))


def check_without_changes(currency: CurrencyAnswer, answers: Answers, book: Book) -> None:
    """A balance that moved, or should have, although no change is listed."""
    first, last = currency.first, currency.last
    if first is None or last is None:
        return
    paid = sum(level.reward.get(currency.name, 0) for level in answers.levels
               if not _is_never_shown(level, currency, []))
    delta = round(last.value - first.value, 6)
    moments = (first.at.session_ms, last.at.session_ms)
    if round(paid, 6) != delta:
        book.add(LOOK, "no-changes", '"%s" goes from %s to %s (at %s)%s, but "money" has no entry '
                 "for it. Find the changes (gamedecon track lists them)." % (
                     currency.name, number(first.value), number(last.value),
                     book.when(last.at.session_ms, first.at.video),
                     " and the levels paid " + number(paid) if paid else ""),
                 first.at.session_ms, about=currency.name, moments=moments,
                 says=(first.value, last.value))
    wins = sum(level.result == "win" for level in answers.levels)
    if won_before_first(currency, answers) is None and wins >= SAME_REWARD \
            and 0 < abs(wins - delta) <= 2:
        book.add(LOOK, "count-and-wins", '%d levels were won, but "%s" rises by %s. If a win pays '
                 "one, the first or last balance or a level is wrong." % (
                     wins, currency.name, number(delta)), first.at.session_ms,
                 about=currency.name, moments=moments, says=(wins, delta))


def check_even_rewards(currency: CurrencyAnswer, answers: Answers, book: Book) -> None:
    """One win that paid something else (or nothing) where all others paid the same."""
    for game in sorted(set(level.game for level in answers.levels)):
        won = [level for level in answers.levels if level.game == game and level.result == "win"]
        amounts = Counter(level.reward.get(currency.name, 0) for level in won)
        if not amounts:
            continue
        usual, count = amounts.most_common(1)[0]
        odd = [level for level in won if level.reward.get(currency.name, 0) != usual]
        if not usual or count < SAME_REWARD or len(odd) != 1 or odd[0] is won[-1]:
            continue
        level, amount = odd[0], odd[0].reward.get(currency.name, 0)
        book.add(LOOK, "odd-reward", '%s paid %s "%s"; the other %d wins paid %s each.' % (
            level.name(), number(amount), currency.name, count, number(usual)), level.end_ms,
                 level.end_ms + UNEXPLAINED_MS, about=currency.name, says=(amount, usual))


def check_level_payments(answers: Answers, book: Book) -> None:
    """Payments that do not go with the result of their level."""
    paid_for = set(change.level for change in answers.money
                   if change.why == "level_reward" and change.delta)
    for game in sorted(set(level.game for level in answers.levels)):
        lost = [level for level in answers.levels
                if level.game == game and level.result in ("fail", "quit")]
        paid = [level for level in lost if any(level.reward.values()) or level.index in paid_for]
        if len(paid) == len(lost) >= AGAIN:
            continue                 # this game pays for a lost level too
        ask([Doubt('%s is answered as "%s", but it has a level reward. Was it won?' % (
            level.name(), level.result), level.end_ms, level.end_ms + 2 * OUTSIDE_MS,
            (level.level, level.result)) for level in paid], "reward-without-win", book)
    for level in answers.levels:
        payments = Counter((change.why, change.currency) for change in answers.money
                           if change.level == level.index)
        bought = max([count for (why, _), count in payments.items() if why == "continue"] or [0])
        spent = max([sum(payments[why, name] for why in IN_LEVEL_SPENDING)
                     for _, name in payments] or [0])
        if bought > level.continues or answers.money and level.sure and spent < level.continues:
            book.add(LOOK, "continues", '%s has "continues" %d, but "money" has %d payment(s) to '
                     "go on in it. How often did the player pay?" % (
                         level.name(), level.continues,
                         bought if bought > level.continues else spent), level.start_ms,
                     level.end_ms, says=(level.continues, bought, spent))


# --- Boosters and blockers --------------------------------------------------------------------

def runs_in(use: UseAnswer, level: LevelAnswer) -> bool:
    """True for a booster that lasts and is running during a part of the level."""
    return use.until is not None and use.at.session_ms < level.end_ms \
        and use.until.session_ms > level.start_ms


def check_uses(answers: Answers, book: Book) -> None:
    levels = {level.index: level for level in answers.levels}
    kinds = {booster.name: booster for booster in answers.boosters}
    for use in answers.booster_uses:
        level = levels.get(use.level) if use.level is not None else None
        booster = kinds.get(use.name)
        if use.until is not None:
            _check_lasting(use, level, answers, book)
        elif level is not None:
            _check_use_place(use, level, booster, answers, book)
        if level is not None and booster is not None \
                and _is_before_first(booster, level, use.at.session_ms, answers):
            book.add(WRONG, "use-before-first-level", '"%s" was used in %s, but its first level '
                     "is %d, and that was not played before. If it was there when the recording "
                     'began, say "or_earlier".' % (use.name, level.name(), booster.first_level),
                     use.at.session_ms, about=use.name, says=(level.level, booster.first_level))


def _check_use_place(use: UseAnswer, level: LevelAnswer, booster: Optional[ThingAnswer],
                     answers: Answers, book: Book) -> None:
    """A use happens in its level; only a pre-level booster can be chosen before it."""
    at = use.at.session_ms
    other = _level_at(at, level, answers)
    before = at < level.start_ms - OUTSIDE_MS
    if before and other is None and booster is not None and booster.kind.lower().startswith("pre"):
        return
    if other is not None and not level.start_ms <= at <= level.end_ms \
            or at > level.end_ms + OUTSIDE_MS or before:
        book.add(WRONG if other else LOOK, "use-outside-level", '"%s" was used at %s s, but its '
                 'level is %s (%s)%s. "level" is the position in "levels", from 0.' % (
                     use.name, seconds(use.at.ms), level.name(), _times(level),
                     "; that is the time of " + other.name() if other else ""), at,
                 about=use.name, says=(level.level,))


def _check_lasting(use: UseAnswer, level: Optional[LevelAnswer], answers: Answers,
                   book: Book) -> None:
    """A booster that lasts counts in every level it runs through, so one entry is enough."""
    assert use.until is not None
    start, end = use.at.session_ms, use.until.session_ms
    if answers.levels and not any(runs_in(use, one) for one in answers.levels):
        book.add(LOOK, "use-without-level", '"%s" runs from %s to %s s, but no level is played in '
                 "that time. When did it begin and end?" % (
                     use.name, seconds(use.at.ms), seconds(use.until.ms)), start, end,
                 about=use.name)
    elif level is not None and not runs_in(use, level):
        book.add(LOOK, "use-outside-level", '"%s" runs from %s to %s s, but its level is %s (%s). '
                 '"level" is the position in "levels", from 0.' % (
                     use.name, seconds(use.at.ms), seconds(use.until.ms), level.name(),
                     _times(level)), start, end, about=use.name, says=(level.level,))
    for other in answers.booster_uses:
        if other is not use and other.name == use.name and start < other.at.session_ms < end:
            book.add(LOOK, "use-in-use", '"%s" is entered at %s s, while the one from %s s still '
                     "runs. One entry counts in every level it runs through: was it used again?"
                     % (use.name, seconds(other.at.ms), seconds(use.at.ms)), other.at.session_ms,
                     about=use.name)


def _is_of(thing: ThingAnswer, level: LevelAnswer, answers: Answers) -> bool:
    """True when a booster or blocker surely belongs to the game of a level."""
    return level.game == thing.game or not thing.game \
        and len(set(one.game for one in answers.levels)) == 1


def _is_before_first(thing: ThingAnswer, level: LevelAnswer, at: int, answers: Answers) -> bool:
    """True when a thing is met before its first level can have been reached. An old level played
    again, or a stage of an event with numbers of its own, says nothing."""
    first = thing.first_level
    if first is None or thing.or_earlier or not thing.sure or not level.sure or level.label \
            or level.level is None or level.level >= first or not _is_of(thing, level, answers):
        return False
    return not any(one.level is not None and one.level >= first and one.start_ms < at
                   and one.game == level.game for one in answers.levels)


def check_first_levels(answers: Answers, book: Book) -> None:
    """The first level of a blocker against the boards on which it was counted."""
    for blocker in answers.blockers:
        first = blocker.first_level
        if first is None:
            continue
        counted = [level for level in answers.levels if level.board is not None
                   and level.board.blockers_counted and _is_of(blocker, level, answers)]
        having = [level for level in counted
                  if level.board.blockers.get(blocker.name)]  # type: ignore[union-attr]
        for level in having:
            at = level.board.at.session_ms  # type: ignore[union-attr]
            if _is_before_first(blocker, level, at, answers):
                book.add(WRONG, "blocker-before-first-level", 'The board of %s has "%s", but its '
                         "first level is %d, and that was not played before." % (
                             level.name(), blocker.name, first), at, about=blocker.name,
                         says=(level.level, first))
        without = [level for level in counted if level.level == first and level not in having]
        if without and having and not blocker.or_earlier \
                and not any(level.level == first for level in having):
            book.add(LOOK, "blocker-first-level", 'The first level of "%s" is %d, but the board '
                     "of %s was counted without it. The first board that has it is that of %s."
                     % (blocker.name, first, without[0].name(), having[0].name()),
                     without[0].board.at.session_ms, about=blocker.name,  # type: ignore
                     says=(first, having[0].level))


# --- Level numbers ------------------------------------------------------------------------------

@dataclass
class Doubt:
    """One place of a question that a game can raise again and again."""
    text: str
    start: int
    end: int
    says: Tuple[Said, ...]
    moments: Tuple[int, ...] = ()


def ask(doubts: Sequence[Doubt], kind: str, book: Book) -> None:
    """Ask about every place; what happens again and again is the way of the game and is asked
    once, for exactly these places: one more, and the question comes back."""
    if len(doubts) < AGAIN:
        for one in doubts:
            book.add(LOOK, kind, one.text, one.start, one.end, says=one.says, moments=one.moments)
        return
    places = ["%s %s s" % (name, seconds(ms)) for name, ms, _ in
              (book.place(one.end if one.moments else one.start) for one in doubts)]
    first = doubts[0]
    book.add(LOOK, kind, first.text + " The same happens %d times in this game (at %s%s): if that "
             "is its way, settle this once." % (
                 len(doubts), ", ".join(places[:MOST_NAMED]),
                 " ..." if len(places) > MOST_NAMED else ""), first.start, first.end,
             says=("%d times" % len(doubts), checksum(
                 [place + str(one.says) for place, one in zip(places, doubts)])),
             moments=first.moments)


def check_numbers(answers: Answers, book: Book) -> None:
    """Numbers go up by one after a win and stay after anything else; else ask."""
    for game in sorted(set(level.game for level in answers.levels)):
        levels = [level for level in answers.levels if level.game == game]
        odd: Dict[str, List[Doubt]] = defaultdict(list)
        for first, second in zip(levels, levels[1:]):
            kind, text = _odd_step(first, second)
            if kind in ("up", "next-after-loss") and first.end.video != second.start.video:
                continue             # levels may have been played between two recordings
            if kind:
                odd[kind].append(Doubt(
                    text, first.end_ms, second.start_ms + SLIP_MS, (first.level, second.level),
                    (first.start_ms + SLIP_MS, first.end_ms, second.start_ms + SLIP_MS)))
        for kind, found in odd.items():
            ask(found, "level-" + kind, book)


def _odd_step(first: LevelAnswer, second: LevelAnswer) -> Tuple[str, str]:
    """(kind, sentence) of what is odd about two consecutive tries of one game, or ("", "")."""
    if first.level is None or second.level is None:
        return "", ""
    step = second.level - first.level
    names = "%s (%s) is followed by %s (%s)" % (first.name(), first.result, second.name(),
                                               _times(second, first.end.video))
    if step == 0 and first.result == "win":
        return "repeats", names + ": the same number after a win. Is a number or the result " \
            "wrong, or was it one level that something interrupted?"
    if step < 0 and first.result == "win":
        return "goes-back", names + ": the number goes back. Check both numbers on screen."
    if step < 0:
        return "back-after-loss", names + ": the number goes back. Check both numbers on screen."
    if step > 1:
        return "up", names + ": %s missing in between. Check both numbers, and look for a " \
            "level that is not answered." % ("level %d is" % (first.level + 1) if step == 2
                                             else "levels %d to %d are" % (first.level + 1,
                                                                           second.level - 1))
    if step == 1 and first.result != "win":
        return "next-after-loss", names + ": the next number, although it was not won. Was it " \
            "won in the end?"
    return "", ""
