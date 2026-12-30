"""The economy of the answers: the balance of every currency, and its totals.

The agent says why a balance changed; what follows from that is added up here, in one place. A sum
says what it rests on: `remarks` names an end that nobody read and the changes that are in doubt.
"""
import math
import statistics
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .answers import Answers, Balance, CurrencyAnswer, MoneyAnswer
from .data import timecode
from .model import NOT_SURE, CounterEvent, CounterReading, CurrencyTotals, Timeline, level_text
from .report import exact_amount

MS_PER_MINUTE = 60000.0
SAME_MOMENT_MS = 2000             # a balance read this close to a change may show either side

# Changes that are neither earned nor spent: a jump between two recording files, and a
# reset (prestige) that takes the currency away without buying anything.
NOT_EARNED_OR_SPENT = ("between_recordings", "reset")


def balances(answers: Answers) -> Dict[str, List[CounterReading]]:
    """Every balance the answers name, in order: the readings behind counters.csv."""
    readings: Dict[str, List[CounterReading]] = {}
    for currency in answers.currencies:
        shown = [(balance.at, balance.value) for balance in (currency.first, currency.last)
                 if balance is not None]
        shown += [(change.at, change.after) for change in answers.money
                  if change.currency == currency.name]
        readings[currency.name] = [CounterReading(at, value) for at, value in
                                   sorted(shown, key=lambda entry: entry[0].session_ms)]
    return readings


def currency_rows(answers: Answers, events: Sequence[CounterEvent], timeline: Timeline
                  ) -> List[CurrencyTotals]:
    """Totals per currency, and what its balance moved that no money entry explains."""
    rows = []
    for currency in answers.currencies:
        mine = [event for event in events if event.counter == currency.name]
        start, end = _start_and_end(currency, mine)
        totals = _totals_of(currency.name, mine, timeline, start, end)
        totals.remarks = _remarks(currency, end, [change for change in answers.money
                                                  if change.currency == currency.name]) or None
        if start is not None and end is not None:
            rest = round(end - start - sum(event.delta for event in mine), 9)
            totals.unexplained = rest or None
        stood_still = start is not None and start == end and not any(
            currency.name in level.reward for level in answers.levels)
        if not mine and not stood_still:
            # Without a single entry "earned 0" would be a false fact, not a sum.
            totals.earned = totals.spent = totals.spend_per_fail = None
            totals.earned_per_play_minute = totals.spent_per_play_minute = None
        rows.append(totals)
    return rows


def _start_and_end(currency: CurrencyAnswer, mine: Sequence[CounterEvent]
                   ) -> Tuple[Optional[float], Optional[float]]:
    """The balance before the first change and after the last one. A balance can often be read
    for the first time when a change has already happened, and then the change knows better."""
    first, last = currency.first, currency.last
    start = first.value if first else None
    end = last.value if last else None
    if mine and (first is None or first.at.session_ms >= mine[0].frame.session_ms
                 or _shows(first, mine[0], mine[0].after)):
        start = mine[0].before
    if mine and (last is None or last.at.session_ms <= mine[-1].frame.session_ms
                 or _shows(last, mine[-1], mine[-1].before)):
        end = mine[-1].after
    return start, end


def _shows(balance: Balance, change: CounterEvent, value: float) -> bool:
    """Whether a balance read at the moment of a change shows this side of it."""
    return balance.value == value \
        and abs(balance.at.session_ms - change.frame.session_ms) <= SAME_MOMENT_MS


def _remarks(currency: CurrencyAnswer, end: Optional[float], changes: Sequence[MoneyAnswer]
             ) -> List[str]:
    """What a sum that adds up does not show: an end that nobody read, and entries in doubt."""
    remarks = []
    last, unsure = currency.last, [change for change in changes if not change.sure]
    if last is not None and end is not None and last.value != end:
        remarks.append("The balance at the end is added up, not read: the last one in the answers "
                       "is %s at %s %s." % (exact_amount(last.value), last.at.video,
                                            timecode(last.at.ms)))
    if unsure:
        remarks.append("%d of the %d changes %s %s: %s in all." % (
            len(unsure), len(changes), "is" if len(unsure) == 1 else "are", NOT_SURE,
            exact_amount(sum(change.delta for change in unsure), sign=True)))
    return remarks


def _totals_of(counter: str, mine: Sequence[CounterEvent], timeline: Timeline,
               start: Optional[float], end: Optional[float]) -> CurrencyTotals:
    """What was earned and spent, per level, source, fail, continue and minute of play. `mine` are
    the changes of this currency; those between recording files count in no total."""
    counted = [event for event in mine if event.label not in NOT_EARNED_OR_SPENT]
    gains = [event for event in counted if event.delta > 0]
    costs = [event for event in counted if event.delta <= 0]
    earned = round(sum(event.delta for event in gains), 9)
    spent = round(sum(-event.delta for event in costs), 9)
    failed = {attempt.index for attempt in timeline.attempts if attempt.result == "fail"}
    continues = [-event.delta for event in counted if event.label == "continue"]
    minutes = sum(run.duration_ms for run in timeline.runs if run.role == "play") / MS_PER_MINUTE
    return CurrencyTotals(
        counter=counter, earned=earned, spent=spent, start_balance=start, end_balance=end,
        earned_by_level=_added_up((level_text(event.level, event.game), event.delta)
                                  for event in gains if event.level is not None),
        earned_by_label=_added_up((event.label, event.delta) for event in gains),
        spent_by_label=_added_up((event.label, -event.delta) for event in costs),
        spend_per_fail=_rate(sum(-event.delta for event in costs if event.attempt_index in failed),
                             len(failed)),
        typical_continue_price=statistics.median(continues) if continues else None,
        earned_per_play_minute=_rate(earned, minutes), spent_per_play_minute=_rate(spent, minutes),
        reset=round(sum(-event.delta for event in mine if event.label == "reset"), 9),
        between_recordings=round(sum(event.delta for event in mine
                                     if event.label == "between_recordings"), 9),
        earned_by_source=_added_up((event.source, event.delta) for event in gains
                                   if event.source) or None,
        spent_by_source=_added_up((event.source, -event.delta) for event in costs
                                  if event.source and event.delta) or None,
        unexplained=None, remarks=None)


def _added_up(amounts: Iterable[Tuple[str, float]]) -> Dict[str, float]:
    total: Dict[str, float] = {}
    for name, amount in amounts:
        total[name] = total.get(name, 0) + amount
    return {name: round(amount, 9) for name, amount in total.items()}


def _rate(amount: float, per: float) -> Optional[float]:
    """An amount per something, with one decimal; below 10 with three digits that count, because
    0.045 dollars a minute are not 0."""
    if per <= 0:
        return None
    rate = amount / per
    digits = 2 - math.floor(math.log10(abs(rate))) if rate else 1
    return round(rate, max(1, digits))
