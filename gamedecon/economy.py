"""The economy: every change of a currency, what it most likely was, and the totals.

Labels come from the screen roles of the rules (never from screen names), so the same code
works for any game: a rise on a win screen is a level reward, a drop in the shop a purchase,
a drop on a continue offer a continue, a drop that matches a booster's price a booster. The
rules are listed, in order, in docs/DESIGN_RULES.md ("Economy events"); the first
one that matches wins.
"""
import math
import statistics
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .counters import (STALE_GAP_MS, STALE_MAX_MS, VALUE_STATUSES, Change, counter_changes,
                       read_one)
from .features import fill_balances
from .model import (Attempt, BoosterUse, CounterEvent, CounterReading, CurrencyTotals, Frame,
                    FrameRef, ScreenRun, Timeline, VideoInfo, level_text)
from .rules import DEFAULT_SUFFIXES, CounterRule, RewardRule, Rules

# How many sampling steps a counter may be out of view before a change is less certain: a
# change seen right after a short absence is still exactly placed.
HIDDEN_STEPS_ALLOWED = 2
MS_PER_MINUTE = 60000.0


def _frame_key(video: str, ms: int) -> str:
    return "%s@%d" % (video, ms)


class _Context:
    """Lookups the labelling rules need: screens of frames, runs, attempts and videos."""

    def __init__(self, frames: Sequence[Frame], timeline: Timeline, videos: Sequence[VideoInfo],
                 rules: Rules, readings: Optional[Dict[str, List[CounterReading]]] = None
                 ) -> None:
        self.readings = readings or {}
        self.changes: Dict[str, List[Change]] = {}
        self.frames = {_frame_key(frame.video, frame.ms): frame for frame in frames}
        self.runs = timeline.runs
        self.attempts = timeline.attempts
        self.videos = {video.name: video for video in videos}
        self.rules = rules

    def screen_of(self, reading: CounterReading) -> str:
        return self.frames[_frame_key(reading.frame.video, reading.frame.ms)].screen

    def role_of(self, reading: CounterReading) -> str:
        return self.rules.role_of(self.screen_of(reading))

    def line_ms(self, reading: CounterReading) -> int:
        return self.frames[_frame_key(reading.frame.video, reading.frame.ms)].duration_ms

    def runs_between(self, first: CounterReading, second: CounterReading) -> List[ScreenRun]:
        """Runs that lie strictly between two moments."""
        return [run for run in self.runs
                if run.start.session_ms > first.frame.session_ms
                and run.end.session_ms < second.frame.session_ms]

    def run_at(self, session_ms: int) -> Optional[ScreenRun]:
        """The run that holds a moment."""
        for run in self.runs:
            if run.start.session_ms <= session_ms <= run.end.session_ms:
                return run
        return None

    def play_ms(self, start_ms: int, end_ms: int, roles: Sequence[str] = ("play",)) -> int:
        """Time on play screens (or on known screens with one of `roles`) between two moments of
        the session."""
        return sum(max(0, min(run.start.session_ms + run.duration_ms, end_ms)
                       - max(run.start.session_ms, start_ms))
                   for run in self.runs
                   if run.role in roles
                   and (run.role != "other" or run.screen != self.rules.default))

    def attempt_at(self, session_ms: int) -> Optional[Attempt]:
        """The attempt whose window (window_start to the end of its result) holds a moment."""
        for attempt in self.attempts:
            start = (attempt.window_start or attempt.start).session_ms
            last = attempt.result_end or attempt.end
            if start <= session_ms <= last.session_ms:
                return attempt
        return None

    def contiguous(self, first: CounterReading, second: CounterReading) -> bool:
        """False when a change spans a file boundary with a long or unknown pause."""
        return self.joined(first.frame, second.frame)

    def joined(self, first: FrameRef, second: FrameRef) -> bool:
        """The same for two frames."""
        if first.video == second.video:
            return True
        gap = self.videos[second.video].gap_before_ms
        return gap is not None and gap <= self.rules.max_gap_ms


# --- Labels -------------------------------------------------------------------------------

def _booster_for_price(change: Change, uses: Sequence[BoosterUse], context: _Context,
                       role: str) -> str:
    """The booster whose price this drop is, or "" (rule 2 of the economy rules)."""
    priced = [booster for booster in context.rules.boosters
              if booster.price is not None and booster.price.counter == change.counter
              and abs(booster.price.amount - (change.before - change.after)) < 1e-9]
    if len(priced) != 1:
        return ""
    name = priced[0].name
    near = [use for use in uses if use.name == name
            and abs(use.frame.session_ms - change.first.frame.session_ms) <= context.rules.settle_ms]
    if near or role in ("play", "overlay"):
        return name
    return ""


def _after_continue(change: Change, context: _Context) -> bool:
    """True when a drop shows on a continue screen or within settle_ms after one, or when the
    balance was last seen on a continue offer and no shop came in between (the balance often
    shows only on the offer, and next only after the level)."""
    if context.role_of(change.first) == "continue":
        return True
    if context.role_of(change.previous) == "continue" and not any(
            run.role == "shop" and not run.restored
            for run in context.runs_between(change.previous, change.first)):
        return True
    moment = change.first.frame.session_ms
    for run in context.runs:
        if run.role == "continue" and 0 <= moment - run.end.session_ms <= context.rules.settle_ms:
            return True
    return False


# A rise this soon after a win screen, with no play in between, is that level's reward: many
# games add it on the next menu, after the win screen has gone.
REWARD_AFTER_WIN_MS = 10000


def _attempt_of_win(run: Optional[ScreenRun], context: _Context) -> Optional[Attempt]:
    """The won attempt a win run belongs to: the last win at or before it (a game may show
    several win screens in a row: a banner, a bonus, a reward summary)."""
    if run is None:
        return None
    found = None
    for attempt in context.attempts:
        if attempt.result == "win" and attempt.result_frame is not None and \
                attempt.result_frame.session_ms <= run.end.session_ms:
            found = attempt
    return found


def _last_win(change: Change, context: _Context) -> Optional[ScreenRun]:
    """The last win run before a rise, with no play since: the level the reward is for."""
    moment = change.first.frame.session_ms
    last = None
    for run in context.runs:
        if run.end.session_ms > moment:
            break
        if run.role in ("win", "fail", "play"):
            last = run
    return last if last is not None and last.role == "win" else None


def _win_before(change: Change, context: _Context) -> Optional[ScreenRun]:
    """The win run a rise follows within REWARD_AFTER_WIN_MS, with no play since."""
    last = _last_win(change, context)
    if last is not None and change.first.frame.session_ms - last.end.session_ms <= \
            REWARD_AFTER_WIN_MS:
        return last
    return None


# Some games add the reward at the last move, a moment before the win banner can be read. A rise
# on a play screen at most this long before the banner is the level's reward; what is picked up
# earlier in the level is not.
REWARD_BEFORE_WIN_MS = 1000


def _paid_after_win(change: Change, attempt: Attempt, context: _Context) -> bool:
    """True when the balance rises again on the attempt's win screens, or within
    REWARD_AFTER_WIN_MS after them with no play in between, and not from an ad."""
    for other in context.changes.get(change.counter, []):
        if other.after <= other.before or \
                other.first.frame.session_ms <= change.first.frame.session_ms or \
                not context.contiguous(other.previous, other.first):
            continue
        role = context.role_of(other.first)
        win = context.run_at(other.first.frame.session_ms) if role == "win" \
            else _win_before(other, context)
        between = context.runs_between(other.previous, other.first)
        if win is not None and _attempt_of_win(win, context) is attempt and \
                not _from_ad(other, role, between, context):
            return True
    return False


def _just_before_win(change: Change, role: str, context: _Context) -> bool:
    """True for a rise on a play screen at most REWARD_BEFORE_WIN_MS before the win screen of
    its own attempt. Only the first run after the play counts (unrecognised frames of a banner
    that is still coming in are skipped), and the balance must not fall back on the win screen:
    then it was a misread, not a reward. When the win is paid after the banner, this rise was
    only picked up in the level."""
    moment = change.first.frame.session_ms
    attempt = context.attempt_at(moment)
    if role != "play" or attempt is None or attempt.result != "win" or \
            _paid_after_win(change, attempt, context):
        return False
    for run in context.runs:
        if run.start.session_ms > moment and run.role != "other":
            return (run.role == "win" and run.start.session_ms - moment <= REWARD_BEFORE_WIN_MS
                    and not any(other.after < other.before and
                                moment < other.first.frame.session_ms <= run.end.session_ms
                                for other in context.changes.get(change.counter, [])))
    return False


# With "next_level_is_win" there is no win screen: the reward shows in the last second of the
# won level, or by the time the next one has been played for a second.
NEXT_LEVEL_REWARD_MS = 1000


def _won_by_next_level(change: Change, context: _Context) -> Optional[Attempt]:
    """The attempt won by the opening of the next level whose reward this rise is, or None. When
    the balance rises more than once around that moment, the rise nearest to it is the reward."""
    moment = change.first.frame.session_ms
    if context.role_of(change.first) not in ("play", "overlay", "other"):
        return None
    for attempt, following in zip(context.attempts, context.attempts[1:]):
        opened = following.start.session_ms
        first, last = attempt.end.session_ms - NEXT_LEVEL_REWARD_MS, opened + NEXT_LEVEL_REWARD_MS
        if attempt.end_reason != "next_level_opened" or not first <= moment <= last:
            continue
        nearest = min((other for other in context.changes[change.counter]
                       if other.after > other.before
                       and first <= other.first.frame.session_ms <= last),
                      key=lambda other: abs(other.first.frame.session_ms - opened))
        return attempt if nearest is change else None
    return None


# A rise seen this soon after the end of an ad is that ad's reward (a short "bonus" popup may
# come between). Later, after play or menus, it may come from anything.
AD_REWARD_WINDOW_MS = 5000
# Play of at least this long before the ad, with the counter hidden, may have earned as well.
PLAY_BEFORE_AD_MS = 5000


def _hidden_play_ms(previous: CounterReading, ad: ScreenRun, context: _Context,
                    roles: Sequence[str] = ("play",)) -> int:
    """How long was played between the last reading of a counter and an ad. A page that opens may
    still show an old balance: when it was seen only that briefly, the reading before counts."""
    sure = first = previous
    for reading in reversed(context.readings.get(previous.counter, [])):
        if reading.status not in VALUE_STATUSES or \
                reading.frame.session_ms >= first.frame.session_ms:
            continue
        if reading.value != previous.value or not context.contiguous(reading, previous):
            break
        if first.frame.session_ms - reading.frame.session_ms - context.line_ms(reading) >= \
                STALE_GAP_MS:
            sure = reading
            break
        first = reading
    rule = next(rule for rule in context.rules.counters if rule.name == previous.counter)
    shown_ms = previous.frame.session_ms + context.line_ms(previous) - first.frame.session_ms
    if shown_ms > (STALE_MAX_MS if rule.stale_ms is None else rule.stale_ms):
        sure = previous
    return context.play_ms(sure.frame.session_ms + context.line_ms(sure), ad.start.session_ms,
                           roles)


def _is_exchange(change: Change, context: _Context) -> bool:
    """True when another currency falls at the moment this one rises, or may have fallen then
    while it was not in view: one was turned into the other."""
    moment = change.first.frame.session_ms
    return any(other.after < other.before
               and context.contiguous(other.previous, other.first)
               and other.previous.frame.session_ms <= moment
               <= other.first.frame.session_ms + context.rules.settle_ms
               for name, changes in context.changes.items() if name != change.counter
               for other in changes)


def _from_ad(change: Change, role: str, between: Sequence[ScreenRun], context: _Context) -> bool:
    """A rise is an ad reward when it shows on an ad or within AD_REWARD_WINDOW_MS after one.
    When the counter was hidden across an ad and also across longer play (before or after the
    ad) or menus, the rise may come from any of them: it is not called an ad reward."""
    moment = change.first.frame.session_ms
    if role == "ad":
        ad = context.run_at(moment)
    else:
        ads = [run for run in between if run.role == "ad" and not run.restored]
        ad = ads[-1] if ads and moment - ads[-1].end.session_ms <= AD_REWARD_WINDOW_MS else None
    return ad is not None and not ad.restored and \
        _hidden_play_ms(change.previous, ad, context) < PLAY_BEFORE_AD_MS


def _play_before_reward_window(change: Change, role: str, context: _Context) -> Optional[int]:
    """For a rise on the screen that follows an ad, when that screen first showed the balance
    from before the ad: how long was played, unseen by the counter, before that ad (known
    screens without a role count as well, they may be a game). None when the rise is not of
    this kind."""
    moment = change.first.frame.session_ms
    window = context.run_at(moment)
    if role in ("play", "win", "fail") or window is None or \
            change.previous.frame.session_ms < window.start.session_ms or \
            _last_win(change, context) is not None or _is_exchange(change, context):
        return None
    earlier = [run for run in context.runs if run.end.session_ms < window.start.session_ms
               and run.role in ("ad", "play", "win", "fail") and not run.restored]
    if not earlier or earlier[-1].role != "ad" or \
            moment - earlier[-1].end.session_ms > AD_REWARD_WINDOW_MS:
        return None
    ad, roles = earlier[-1], ("play", "other")
    if not context.joined(ad.end, change.first.frame):
        return None
    seen = [reading for reading in context.readings.get(change.counter, [])
            if reading.status in VALUE_STATUSES
            and reading.frame.session_ms < ad.start.session_ms]
    if not seen or not context.contiguous(seen[-1], change.first):
        return context.play_ms(0, ad.start.session_ms, roles) if not seen else None
    if seen[-1].value != change.before:
        return None
    return _hidden_play_ms(seen[-1], ad, context, roles)


# Changes that are neither earned nor spent: a jump between two recording files, and a
# reset (prestige) that takes the currency away without buying anything.
NOT_EARNED_OR_SPENT = ("between_recordings", "reset")


def _is_reset(counter: str, previous: CounterReading, first: CounterReading,
              context: _Context) -> bool:
    """A reset is seen on the reset screen itself, or right after it (the counter may be hidden
    there). Reset screens further back do not count: they belong to an earlier moment."""
    resets = context.rules.resets_of(counter)
    if not resets:
        return False
    between = context.runs_between(previous, first)
    return context.screen_of(first) in resets or bool(between and between[-1].screen in resets)


def label_change(change: Change, uses: Sequence[BoosterUse], context: _Context) -> str:
    """The label of one change, by the first matching economy rule (docs/DESIGN_RULES.md)."""
    role = context.role_of(change.first)
    between = context.runs_between(change.previous, change.first)
    inside = context.attempt_at(change.first.frame.session_ms) is not None
    drop = change.after < change.before
    if not context.contiguous(change.previous, change.first):
        return "between_recordings"
    if drop:
        if _is_reset(change.counter, change.previous, change.first, context):
            return "reset"
        booster = _booster_for_price(change, uses, context, role)
        if booster:
            return "booster:" + booster
        if _after_continue(change, context):
            return "continue"
        if role == "shop":
            return "purchase"
        if inside:
            return "in_level_spend"
        return "spend"
    if _from_ad(change, role, between, context):
        return "ad_reward"
    if role == "win" or (any(run.role == "win" for run in between)
                         and context.role_of(change.previous) != "win"):
        return "level_reward"
    if _win_before(change, context) is not None or _just_before_win(change, role, context) or \
            _won_by_next_level(change, context) is not None:
        return "level_reward"
    played = _play_before_reward_window(change, role, context)
    if played is not None and played < PLAY_BEFORE_AD_MS:
        return "ad_reward"
    return "gain"


def _judge(event: CounterEvent, change: Change, context: _Context) -> None:
    """How sure the event is: hidden time, screens in between, rounded balances."""
    first = context.frames.get(_frame_key(change.first.frame.video, change.first.frame.ms))
    if first is not None and first.assumed == "play":
        event.flag("the counter changed on a stretch that was only assumed to be play (no play "
                   "screen was recognised there)", "low")
    step = context.line_ms(change.previous)
    hidden = change.first.frame.session_ms - change.previous.frame.session_ms - step
    event.hidden_ms = max(0, hidden)
    if event.hidden_ms > HIDDEN_STEPS_ALLOWED * max(step, 1):
        roles = {run.role for run in context.runs_between(change.previous, change.first)}
        event.flag("the counter was not visible for %.1f s before this change; several changes "
                   "may be combined" % (event.hidden_ms / 1000.0),
                   "low" if len(roles) > 1 else "medium")
    between = context.runs_between(change.previous, change.first)
    role = context.role_of(change.first)
    if event.label in ("gain", "level_reward") and (
            role == "ad" and event.delta > 0 or any(run.role == "ad" for run in between)):
        event.flag("the counter was hidden across an ad and other screens; the change may come "
                   "from either", "medium")
    elif event.label == "gain" and _play_before_reward_window(change, role, context) is not None:
        event.flag("the balance was first shown after an ad and longer play; the change may come "
                   "from either", "medium")
    if change.resolution > 1:
        event.flag("balance shown rounded to the nearest %g" % change.resolution, "low")
    if event.label == "between_recordings":
        event.flag("the change happened between two recording files", "low")


# --- Rewards named by a popup -------------------------------------------------------------

# How long after a popup its reward may show in the counter: with the amount read, the rise must
# be exactly that much, so there may be a whole ad in between; without it, the first rise counts,
# so it must follow closely.
REWARD_WITH_AMOUNT_MS = 120000
REWARD_WITHOUT_AMOUNT_MS = 10000


@dataclass
class _RewardPopup:
    """One reward popup: usually one run of its screen, more when it was covered for a while."""
    reward: RewardRule
    first: ScreenRun
    last: ScreenRun
    amount: Optional[float]            # None when it was not read
    unread: bool                       # an amount was seen, but it could not be read


def _reward_popup(run: ScreenRun, reward: RewardRule, context: _Context) -> _RewardPopup:
    """One run of a reward popup, with the amount that most of its frames show."""
    if not reward.shows_amount():
        return _RewardPopup(reward, run, run, None, False)
    counter = next(rule for rule in context.rules.counters if rule.name == reward.counter)
    rule = CounterRule(name=reward.source, kind="other", box=reward.box, pattern=reward.pattern,
                       decimals=counter.decimals, suffixes=DEFAULT_SUFFIXES + counter.suffixes)
    read = [read_one(frame, rule, context.rules.min_conf) for frame in context.frames.values()
            if run.start.session_ms <= frame.session_ms <= run.end.session_ms]
    values = [reading.value for reading in read if reading.value is not None]
    return _RewardPopup(reward, run, run, statistics.mode(values) if values else None,
                        not values and any(reading.status in ("unparsed", "clipped")
                                           for reading in read))


def _reward_popups(reward: RewardRule, screen: str, events: Sequence[CounterEvent],
                   context: _Context) -> List[_RewardPopup]:
    """The popups of one reward rule. A popup that comes back (after an ad, or a fade) with the
    same amount, or none that was read, is still the same one, unless its counter rose or a game
    was played between."""
    popups: List[_RewardPopup] = []
    for run in context.runs:
        if run.screen != screen:
            continue
        popup = _reward_popup(run, reward, context)
        before = popups[-1] if popups else None
        if before is not None and (before.amount == popup.amount or before.amount is None
                                   or popup.amount is None) \
                and before.last.end.video == run.start.video \
                and not context.play_ms(before.last.end.session_ms, run.start.session_ms) \
                and not any(event.counter == reward.counter and event.delta > 0
                            and before.first.start.session_ms <= event.frame.session_ms
                            < run.start.session_ms for event in events):
            before.last = run
            before.amount = popup.amount if before.amount is None else before.amount
            before.unread = before.amount is None and (before.unread or popup.unread)
        else:
            popups.append(popup)
    return popups


def _name_sources(events: Sequence[CounterEvent], context: _Context) -> None:
    """Give the rise that follows a reward popup the source the popup names. One popup explains
    one rise, and an amount that was read must match it exactly. With an amount that was seen
    but not read, no rise can be told to be the reward: the first one only gets a note."""
    popups = [popup for screen in context.rules.screens if screen.reward is not None
              for popup in _reward_popups(screen.reward, screen.name, events, context)]
    popups.sort(key=lambda popup: popup.first.start.session_ms)
    for popup in popups:
        reward, amount = popup.reward, popup.amount
        limit = popup.last.end.session_ms + (REWARD_WITHOUT_AMOUNT_MS if amount is None
                                             else REWARD_WITH_AMOUNT_MS)
        for event in events:
            if (event.counter == reward.counter and event.delta > 0 and not event.source
                    and event.label not in NOT_EARNED_OR_SPENT
                    and event.frame.video == popup.first.start.video
                    and popup.first.start.session_ms <= event.frame.session_ms <= limit
                    and (amount is None or abs(event.delta - amount) < 1e-9)):
                if popup.unread:
                    event.flag("a reward popup (%s) came before this change, but its amount could "
                               "not be read, so no source is named" % reward.source)
                else:
                    event.source = reward.source
                break


def build_events(readings: Dict[str, List[CounterReading]], frames: Sequence[Frame],
                 timeline: Timeline, videos: Sequence[VideoInfo], booster_uses: Sequence[BoosterUse],
                 rules: Rules) -> List[CounterEvent]:
    """Every change of every currency counter, labelled and attributed to its attempt. The
    currencies are cleaned here, so the attempts get their balances here as well."""
    context = _Context(frames, timeline, videos, rules, readings)
    currencies = [rule.name for rule in rules.counters if rule.kind == "currency"]
    changes = counter_changes({name: readings[name] for name in currencies if name in readings},
                              frames, rules, lambda name, previous, first: (
                                  not context.contiguous(previous, first)
                                  or _is_reset(name, previous, first, context)))
    context.changes = changes
    fill_balances(timeline.attempts, readings, rules)
    events: List[CounterEvent] = []
    for name in currencies:
        for change in changes.get(name, []):
            attempt = context.attempt_at(change.first.frame.session_ms)
            label = label_change(change, booster_uses, context)
            if label == "between_recordings":
                attempt = None
            elif attempt is None and label == "continue":
                # Paid on the offer, seen only later: it belongs to the attempt of the offer.
                attempt = context.attempt_at(change.previous.frame.session_ms)
            elif label == "level_reward":
                won = _won_by_next_level(change, context)
                attempt = won or attempt or _attempt_of_win(_last_win(change, context), context)
            event = CounterEvent(
                counter=name, frame=change.first.frame, settled=change.settled.frame,
                # Rounded so that 1.15 - 1.05 is 0.1, not 0.09999999999999987.
                delta=round(change.after - change.before, 9), before=change.before,
                after=change.after,
                screen=context.screen_of(change.first), level=attempt.level if attempt else None,
                attempt_index=attempt.index if attempt else None, label=label,
                previous=change.previous.frame)
            _judge(event, change, context)
            if label == "level_reward" and won is not None:
                event.flag("no win screen was seen; the rise at the change of level was taken as "
                           "the reward of the level before it", "medium")
            events.append(event)
    events.sort(key=lambda event: event.frame.session_ms)
    _name_sources(events, context)
    return events


# --- Totals -------------------------------------------------------------------------------

def _first_and_last(series: Sequence[CounterReading]) -> List[Optional[float]]:
    values = [reading.value for reading in series
              if reading.value is not None and reading.status in ("ok", "repaired")]
    return [values[0], values[-1]] if values else [None, None]


def _rate(amount: float, per: float, small_amounts: bool) -> Optional[float]:
    """An amount per something, with one decimal; `small_amounts`: with three digits that count,
    because 0.045 dollars a minute are not 0."""
    if per <= 0:
        return None
    rate = amount / per
    digits = 2 - math.floor(math.log10(abs(rate))) if small_amounts and rate else 1
    return round(rate, max(1, digits))


def currency_totals(events: Sequence[CounterEvent], readings: Dict[str, List[CounterReading]],
                    timeline: Timeline, rules: Rules) -> List[CurrencyTotals]:
    """The economy numbers of every currency counter of the rules."""
    totals = []
    for rule in rules.counters:
        if rule.kind != "currency":
            continue
        start, end = _first_and_last(readings.get(rule.name, []))
        sources = [screen.reward.source for screen in rules.screens
                   if screen.reward is not None and screen.reward.counter == rule.name]
        totals.append(totals_of(rule.name, events, timeline, start, end, sources))
    return totals


def totals_of(counter: str, events: Sequence[CounterEvent], timeline: Timeline,
              start: Optional[float], end: Optional[float], sources: Sequence[str],
              play_ms: Optional[int] = None, small_amounts: bool = False) -> CurrencyTotals:
    """The brief's economy numbers of one currency: earned, spent, per level, per fail, per
    continue and per minute of play. Changes between recording files count in no total.
    `play_ms`: the time played, when somebody knows it better than the attempts do.
    `small_amounts`: rates below 10 keep three digits that count instead of one decimal."""
    if play_ms is None:
        play_ms = sum(attempt.play_ms for attempt in timeline.attempts) or sum(
            run.duration_ms for run in timeline.runs if run.role == "play")
    failed = {attempt.index for attempt in timeline.attempts if attempt.result == "fail"}
    mine = [event for event in events
            if event.counter == counter and event.label not in NOT_EARNED_OR_SPENT]
    earned_by_level: Dict[str, float] = {}
    earned_by_label: Dict[str, float] = {}
    spent_by_label: Dict[str, float] = {}
    for event in mine:
        if event.delta > 0:
            earned_by_label[event.label] = earned_by_label.get(event.label, 0) + event.delta
            if event.level is not None:
                key = level_text(event.level, event.game)
                earned_by_level[key] = earned_by_level.get(key, 0) + event.delta
        else:
            spent_by_label[event.label] = spent_by_label.get(event.label, 0) - event.delta
    earned = round(sum(earned_by_label.values()), 9)
    spent = round(sum(spent_by_label.values()), 9)
    earned_by_label = {label: round(amount, 9) for label, amount in earned_by_label.items()}
    spent_by_label = {label: round(amount, 9) for label, amount in spent_by_label.items()}
    earned_by_level = {level: round(amount, 9) for level, amount in earned_by_level.items()}
    spent_in_fails = sum(-event.delta for event in mine
                         if event.delta < 0 and event.attempt_index in failed)
    continues = [-event.delta for event in mine if event.label == "continue"]
    by_source = {source: round(sum(event.delta for event in mine if event.source == source), 9)
                 for source in sources}
    others = [event for event in events if event.counter == counter]
    reset = round(sum(-event.delta for event in others if event.label == "reset"), 9)
    between = round(sum(event.delta for event in others
                        if event.label == "between_recordings"), 9)
    return CurrencyTotals(
        counter=counter, earned=earned, spent=spent, start_balance=start, end_balance=end,
        earned_by_level=earned_by_level, earned_by_label=earned_by_label,
        spent_by_label=spent_by_label,
        spend_per_fail=_rate(spent_in_fails, len(failed), small_amounts),
        typical_continue_price=statistics.median(continues) if continues else None,
        earned_per_play_minute=_rate(earned, play_ms / MS_PER_MINUTE, small_amounts),
        spent_per_play_minute=_rate(spent, play_ms / MS_PER_MINUTE, small_amounts), reset=reset,
        between_recordings=between, earned_by_source=by_source or None)
