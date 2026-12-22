"""From classified frames to screen runs and level attempts.

Three steps, each with one job:

1. `smooth` (the state machine): fixes single misreads. A short unreadable or out-of-place
   stretch between two stretches of the same screen takes that screen; a result screen that
   cannot have happened (a win right after a fail with no play in between) is relabelled;
   an unreadable stretch right before a result is taken as play. Every change is recorded
   as a `Correction`. An observed win or fail is otherwise never removed, and the state
   machine never invents one.
2. `screen_runs`: consecutive lines of one video with the same screen. Runs never span
   recording files.
3. `build_attempts`: play runs plus result screens become attempts, with retries, quits,
   continues, recordings split into several files, and levels counted when no number is
   shown.

The rules these steps follow are written down in docs/DESIGN_RULES.md (T1-T8),
and each one has a unit test. Thresholds are times, never numbers of lines.
"""
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .data import timecode
from .model import (Attempt, Correction, CoverageItem, Frame, ScanData, ScreenRun, Timeline,
                    VideoInfo)
from .rules import DEFAULT_ROLE, Rules

RESULT_ROLES = ("win", "fail")
# Roles a play stretch of one attempt may be interrupted by without ending the attempt (T4).
PASS_THROUGH_ROLES = ("overlay", "continue", "ad", "shop", "other")


# --- Stretches of frames ------------------------------------------------------------------

@dataclass
class _Stretch:
    """Consecutive frames of one video with the same screen (the working form of a run)."""
    frames: List[Frame]

    @property
    def screen(self) -> str:
        return self.frames[0].screen

    @property
    def video(self) -> str:
        return self.frames[0].video

    @property
    def duration_ms(self) -> int:
        return sum(frame.duration_ms for frame in self.frames)

    @property
    def level(self) -> Optional[int]:
        """The most common level label of the stretch (ties: the first seen)."""
        labels = Counter(frame.level for frame in self.frames if frame.level is not None)
        return labels.most_common(1)[0][0] if labels else None


def _last_label(stretch: _Stretch) -> Optional[int]:
    for frame in reversed(stretch.frames):
        if frame.level is not None:
            return frame.level
    return None


def stretches(frames: Sequence[Frame]) -> List[_Stretch]:
    """Split frames into stretches of the same screen and level label.

    A new video starts a new stretch, and so does a different level number on the same
    screen (level 2 followed straight by level 3 are two stretches); frames without a label
    stay in the stretch they are in.
    """
    result: List[_Stretch] = []
    for frame in frames:
        last = result[-1] if result else None
        same = last is not None and last.video == frame.video and last.screen == frame.screen
        if same and frame.level is not None:
            label = _last_label(last)  # type: ignore[arg-type]
            same = label is None or label == frame.level
        if same:
            last.frames.append(frame)  # type: ignore[union-attr]
        else:
            result.append(_Stretch([frame]))
    return result


def _levels_agree(first: Optional[int], second: Optional[int]) -> bool:
    """Two stretches show the same level unless both show a number and the numbers differ."""
    return first is None or second is None or first == second


def _relabel(stretch: _Stretch, screen: str, reason: str) -> Correction:
    """Give every frame of a stretch a new screen and describe the change."""
    observed = stretch.screen
    observed_level = stretch.level
    for frame in stretch.frames:
        frame.screen = screen
    return Correction(start=stretch.frames[0].ref(), end=stretch.frames[-1].ref(),
                      frames=len(stretch.frames), observed=observed, corrected=screen,
                      observed_level=observed_level, corrected_level=stretch.level,
                      reason=reason)


def _relevel(stretch: _Stretch, level: Optional[int]) -> Correction:
    """Give the level labels of a short stretch the level around it (a misread label)."""
    observed_level = stretch.level
    for frame in stretch.frames:
        if frame.level is not None:
            frame.level = level
            frame.level_repaired = True
    return Correction(start=stretch.frames[0].ref(), end=stretch.frames[-1].ref(),
                      frames=len(stretch.frames), observed=stretch.screen,
                      corrected=stretch.screen, observed_level=observed_level,
                      corrected_level=level,
                      reason="a level label of %s read for %d ms between two stretches of "
                             "level %s was taken as level %s"
                             % (observed_level, stretch.duration_ms, level, level))


# --- Step 1: the state machine ------------------------------------------------------------

def _smooth_flicker(frames: Sequence[Frame], rules: Rules) -> List[Correction]:
    """T2: a short stretch between two stretches of the same screen takes that screen.

    Only unreadable stretches (the default screen, or frames that failed) and stretches of
    non-result screens are smoothed, and only when they last at most `flicker_ms`. A result
    screen is never smoothed away here.
    """
    corrections: List[Correction] = []
    changed = True
    while changed:
        changed = False
        parts = stretches(frames)
        for before, middle, after in zip(parts, parts[1:], parts[2:]):
            if not (before.video == middle.video == after.video):
                continue
            if before.screen != after.screen or not _levels_agree(before.level, after.level):
                continue
            if rules.role_of(middle.screen) in RESULT_ROLES:
                continue
            if middle.duration_ms > rules.flicker_ms:
                continue
            if middle.screen == before.screen:
                # Only the level label flickered (13, 15, 13): the middle takes the outer
                # level. Relabelling the screen would change nothing and loop forever.
                corrections.append(_relevel(middle, before.level if before.level is not None
                                            else after.level))
                changed = True
                break
            what = "unreadable" if middle.screen == rules.default else '"%s"' % middle.screen
            corrections.append(_relabel(
                middle, before.screen,
                "a %s stretch of %d ms between two stretches of \"%s\" was taken as \"%s\""
                % (what, middle.duration_ms, before.screen, before.screen)))
            changed = True
            break
    return corrections


def _default_is_unmatched(rules: Rules) -> bool:
    """True when the default screen only means "no rule matched". An author can also give the
    name a meaning, by a screen rule of that name or by a role."""
    return rules.role_of(rules.default) == DEFAULT_ROLE and \
        all(rule.name != rules.default for rule in rules.screens)


def _restore_recognised(frames: Sequence[Frame], corrections: Sequence[Correction],
                        rules: Rules) -> List[Correction]:
    """T2, only in a game without levels: a short screen that a rule recognised does not become
    an unmatched one, because "no rule matched" is not a screen that could go on behind it.
    Returns the corrections that stay.

    The frames are marked `restored`: their time counts and their counters are read, but one
    may be a misread inside an unmatched ad, so they decide nothing. Play stays smoothed, and
    this runs after T3, which sees the unmatched stretch as a whole.
    """
    if not rules.level.none or not _default_is_unmatched(rules):
        return list(corrections)
    position = {(frame.video, frame.ms): number for number, frame in enumerate(frames)}
    kept = []
    for correction in corrections:
        first = position[(correction.start.video, correction.start.ms)]
        part = frames[first:first + correction.frames]
        if (correction.corrected != rules.default or correction.observed == rules.default
                or rules.role_of(correction.observed) == "play"
                or any(frame.screen != rules.default for frame in part)):
            kept.append(correction)
            continue
        for frame in part:
            frame.screen = correction.observed
            frame.restored = True
    return kept


@dataclass
class _ResultCheck:
    """What has happened since the last result screen, for the T3 checks."""
    last_result_role: str = ""
    play_since: bool = False
    menu_since: bool = False
    long_unmatched_since: bool = False
    # The unreadable stretches since the last result (an ad, if the same result comes back).
    unmatched: List[_Stretch] = field(default_factory=list)


def _fix_impossible_results(frames: Sequence[Frame], rules: Rules
                            ) -> Tuple[List[Correction], List[CoverageItem]]:
    """T3: correct result screens that cannot have happened, and assume missed play.

    * A result of the other kind right after a result, with no play and no long unreadable
      stretch in between, cannot be real (a win cannot follow a fail without play). It takes
      the screen around it, or the default screen.
    * An unreadable stretch of at least `min_play_ms` right before a result, with no play
      since the last result or menu, is taken as play.
    """
    corrections: List[Correction] = []
    items: List[CoverageItem] = []
    parts = stretches(frames)
    check = _ResultCheck()
    for number, stretch in enumerate(parts):
        role = rules.role_of(stretch.screen)
        previous = parts[number - 1] if number > 0 else None
        following = parts[number + 1] if number + 1 < len(parts) else None
        if role in RESULT_ROLES:
            impossible = (check.last_result_role and check.last_result_role != role
                          and not check.play_since and not check.long_unmatched_since)
            if impossible:
                around = rules.default
                if previous is not None and following is not None and \
                        previous.screen == following.screen:
                    around = previous.screen
                correction = _relabel(stretch, around, "a \"%s\" screen right after a \"%s\" "
                                      "result with no play in between cannot be real"
                                      % (stretch.screen, check.last_result_role))
                corrections.append(correction)
                items.append(CoverageItem(
                    kind="state_correction", severity="problem",
                    detail="A %s screen was seen at %s right after a %s with no play in between; it "
                           "was taken as a misread (%s)." % (
                               role, timecode(stretch.frames[0].ms), check.last_result_role,
                               around),
                    frame=correction.start, end=correction.end))
                continue
            shown_again = (check.last_result_role == role and not check.play_since
                           and previous is not None and previous.screen == rules.default
                           and previous.video == stretch.video)
            if shown_again:
                # GD-02: the game shows an ad and then the same result screen again. The
                # stretch in between is not play; it is most likely the ad.
                gap = [part for part in check.unmatched if part.video == stretch.video]
                corrections += _mark_ad_gap(gap, rules)
                items.append(CoverageItem(
                    kind="state_correction", severity="warning",
                    detail="The %s screen was shown again at %s after %.1f s of unrecognised "
                           "screens with no play in between; it was taken as the same result and "
                           "the time in between as an ad." % (
                               role, timecode(stretch.frames[0].ms),
                               sum(part.duration_ms for part in gap) / 1000.0),
                    frame=gap[0].frames[0].ref(), end=gap[-1].frames[-1].ref()))
                check = _ResultCheck(last_result_role=role)
                continue
            assumed = (previous is not None and previous.screen == rules.default
                       and previous.video == stretch.video and not check.play_since
                       and previous.duration_ms >= rules.min_play_ms)
            if assumed:
                for frame in previous.frames:
                    frame.assumed = "play"
                correction = _relabel(previous, _play_screen(rules),
                                      "play assumed before a %s result" % role)
                corrections.append(correction)
                items.append(CoverageItem(
                    kind="state_correction", severity="warning",
                    detail="No play screen was recognised before the %s at %s; the unreadable "
                           "stretch before it was taken as play." % (
                               role, timecode(stretch.frames[0].ms)),
                    frame=correction.start, end=correction.end))
            check = _ResultCheck(last_result_role=role)
        elif role == "play":
            check.play_since = True
        elif role == "menu":
            check.menu_since = True
            check.last_result_role = ""
        elif stretch.screen == rules.default:
            check.unmatched.append(stretch)
            if stretch.duration_ms >= rules.min_play_ms:
                check.long_unmatched_since = True
    return corrections, items


def _mark_ad_gap(gap: Sequence[_Stretch], rules: Rules) -> List[Correction]:
    """Mark the unreadable stretches between a result and the same result shown again as an
    ad: the rules' first ad screen when there is one, and frames that no counter is read on."""
    corrections = []
    for part in gap:
        for frame in part.frames:
            frame.assumed = "ad"
        if rules.ad_screens:
            corrections.append(_relabel(part, rules.ad_screens[0],
                                        "an unreadable stretch between a result and the same "
                                        "result shown again was taken as an ad"))
    return corrections


def _play_screen(rules: Rules) -> str:
    """The screen name used for play that had to be assumed."""
    return rules.play_screens[0] if rules.play_screens else rules.default_with_level


def smooth(frames: Sequence[Frame], rules: Rules) -> Tuple[List[Correction], List[CoverageItem]]:
    """Run the state machine over classified frames (sets `frame.screen`).

    Returns every correction and the coverage items that need the owner's attention.
    """
    flicker = _smooth_flicker(frames, rules)
    impossible, items = _fix_impossible_results(frames, rules)
    flicker += _smooth_flicker(frames, rules)
    flicker = _restore_recognised(frames, flicker, rules)
    for correction in flicker:
        items.append(CoverageItem(kind="state_correction", severity="info",
                                  detail=correction.reason[0].upper() + correction.reason[1:] + ".",
                                  frame=correction.start, end=correction.end))
    return flicker + impossible, items


# --- Step 2: screen runs ------------------------------------------------------------------

def screen_runs(frames: Sequence[Frame], rules: Rules) -> List[ScreenRun]:
    """Group frames into runs of one screen. Runs never span recording files."""
    runs = []
    for stretch in stretches(frames):
        inferred = sum(1 for frame in stretch.frames if frame.screen != frame.observed_screen)
        runs.append(ScreenRun(screen=stretch.screen, role=rules.role_of(stretch.screen),
                              start=stretch.frames[0].ref(), end=stretch.frames[-1].ref(),
                              duration_ms=stretch.duration_ms, frames=len(stretch.frames),
                              level=stretch.level, inferred_frames=inferred,
                              restored=stretch.frames[0].restored))
    return runs


def time_split_seconds(runs: Sequence[ScreenRun]) -> Dict[str, float]:
    """Seconds per screen role, for the report's "where the time went"."""
    seconds: Dict[str, float] = Counter()
    for run in runs:
        seconds[run.role] += run.duration_ms / 1000.0
    return dict(seconds)


# --- Step 3: attempts ---------------------------------------------------------------------

@dataclass
class _Open:
    """An attempt being built."""
    attempt: Attempt
    labels: Counter = field(default_factory=Counter)
    repaired: bool = False
    continue_pending: bool = False


class _AttemptBuilder:
    """Walks through the runs once and builds the attempts (T4-T7)."""

    def __init__(self, runs: Sequence[ScreenRun], stretch_list: Sequence[_Stretch],
                 videos: Sequence[VideoInfo], rules: Rules) -> None:
        self.runs = runs
        self.stretch_list = stretch_list
        self.videos = {video.name: video for video in videos}
        self.rules = rules
        self.attempts: List[Attempt] = []
        self.items: List[CoverageItem] = []
        self.current: Optional[_Open] = None
        self.window_start = runs[0].start if runs else None
        self.menu_since_last_result = False
        # Another screen (an ad, a shop) was seen since the last result: a result screen seen
        # again after it is still the same result, but the attempt does not stretch over it.
        self.away_since_last_result = False
        # A doubt about the attempt being opened, found before it exists (T6).
        self.pending_flag = ""
        # Attempts that another level ended while a continue offer was still open.
        self.offer_open: List[Attempt] = []

    def min_play_ms(self, run: ScreenRun) -> int:
        return self.rules.min_play_ms_at(self.videos[run.start.video].step_ms)

    def build(self) -> List[Attempt]:
        previous: Optional[ScreenRun] = None
        for number, run in enumerate(self.runs):
            if previous is not None and previous.start.video != run.start.video:
                self.cross_boundary(previous, run)
            self.take(run, self.stretch_list[number])
            previous = run
        if self.current is not None:
            self.finish("open", "recording_ended")
        if self.rules.level.next_level_is_win:
            self.win_by_next_level()
        return self.attempts

    def win_by_next_level(self) -> None:
        """T4: the rules say that the next level opens only after a win."""
        for attempt in next_level_opened(self.attempts):
            if attempt not in self.offer_open:
                attempt.result = "win"
                attempt.end_reason = "next_level_opened"
                attempt.flag("no result screen was seen; it was taken as a win because the next "
                             "level opened", "medium")

    # Each kind of run.

    def take(self, run: ScreenRun, stretch: _Stretch) -> None:
        role = run.role
        if self.current is None and role not in RESULT_ROLES:
            self.away_since_last_result = True
        if role == "play":
            self.take_play(run, stretch)
        elif role in RESULT_ROLES:
            self.take_result(run)
        elif role == "menu":
            self.take_menu(run)
        elif role == "continue" and self.current is not None:
            self.current.continue_pending = True

    def take_play(self, run: ScreenRun, stretch: _Stretch) -> None:
        current = self.current
        if current is not None and run.level is not None:
            known = current.labels.most_common(1)[0][0] if current.labels else None
            if known is not None and known != run.level:
                if current.continue_pending:
                    self.offer_open.append(current.attempt)
                self.finish("unknown", "level_changed")
                current = None
        if current is None:
            if run.duration_ms < self.min_play_ms(run):
                self.items.append(CoverageItem(
                    kind="short_play_ignored", severity="warning",
                    detail="A play stretch of %d ms at %s was too short to count as an attempt."
                           % (run.duration_ms, timecode(run.start.ms)),
                    frame=run.start, end=run.end, level=run.level))
                return
            current = self.open(run)
        if current.continue_pending:
            current.attempt.continues += 1
            current.continue_pending = False
        self.add_play(current, run, stretch)

    def take_result(self, run: ScreenRun) -> None:
        if self.current is None:
            if self.is_reread(run):
                if not self.away_since_last_result:
                    self.attempts[-1].result_end = run.end
                self.window_start = None
                return
            self.current = self.open(run, without_play=True)
        result = "win" if run.role == "win" else "fail"
        attempt = self.current.attempt
        attempt.result_frame = run.start
        attempt.result_end = run.end
        attempt.result_screen = run.screen
        if run.frames == 1:
            attempt.flag("the %s screen was seen on one sampled frame only" % result, "medium")
        self.finish(result, "")
        self.menu_since_last_result = False
        self.away_since_last_result = False
        self.window_start = None

    def take_menu(self, run: ScreenRun) -> None:
        current = self.current
        if current is not None and run.duration_ms >= self.min_play_ms(run):
            if current.continue_pending:
                current.attempt.flag("the continue offer was declined", "medium")
                self.finish("fail", "continue_declined")
            else:
                self.finish("unknown", "left_to_menu")
        if self.current is None:
            self.menu_since_last_result = True
            self.window_start = None

    def is_reread(self, run: ScreenRun) -> bool:
        """A result screen seen again right after the same result (T3, first case)."""
        if not self.attempts or self.menu_since_last_result:
            return False
        last = self.attempts[-1]
        return last.result == ("win" if run.role == "win" else "fail") and \
            last.result_end is not None

    # Opening, extending and closing attempts.

    def open(self, run: ScreenRun, without_play: bool = False) -> _Open:
        attempt = Attempt(index=len(self.attempts) + 1, level=None, level_source="label",
                          try_number=0, start=run.start, end=run.start, play_ms=0, total_ms=0,
                          segments=0, result="open", window_start=self.window_start or run.start)
        if without_play:
            attempt.flag("no play screen was recognised before this result", "low")
            self.items.append(CoverageItem(
                kind="result_without_play", severity="problem",
                detail="A %s screen at %s had no play before it; the attempt was kept with no "
                       "play time." % (run.screen, timecode(run.start.ms)),
                frame=run.start, end=run.end, attempt_index=attempt.index))
        self.check_replay_after_win(run)
        self.current = _Open(attempt=attempt)
        return self.current

    def check_replay_after_win(self, run: ScreenRun) -> None:
        """T6: play of the won level again with no menu in between is suspicious."""
        if not self.attempts or self.menu_since_last_result:
            return
        last = self.attempts[-1]
        if last.result == "win" and run.level is not None and run.level == last.level:
            message = "the same level was played again right after a win, without a menu"
            last.flag(message, "low")
            self.pending_flag = message

    def add_play(self, current: _Open, run: ScreenRun, stretch: _Stretch) -> None:
        attempt = current.attempt
        attempt.end = run.end
        attempt.play_ms += run.duration_ms
        attempt.segments += 1
        for frame in stretch.frames:
            if frame.level is not None:
                current.labels[frame.level] += 1
                current.repaired = current.repaired or frame.level_repaired

    def finish(self, result: str, end_reason: str) -> None:
        current = self.current
        if current is None:
            return
        attempt = current.attempt
        attempt.result = result
        attempt.end_reason = end_reason
        if current.labels:
            attempt.level = current.labels.most_common(1)[0][0]
        if current.repaired:
            attempt.flag("the level number was read only after repairing look-alike letters",
                         "medium")
        if self.pending_flag:
            attempt.flag(self.pending_flag, "low")
            self.pending_flag = ""
        attempt.total_ms = _total_ms(attempt, self.videos)
        self.attempts.append(attempt)
        self.current = None

    def cross_boundary(self, previous: ScreenRun, run: ScreenRun) -> None:
        """What a change of recording file does to an open attempt (docs/DESIGN_RULES.md)."""
        video = self.videos[run.start.video]
        gap = video.gap_before_ms
        gap_text = "unknown" if gap is None else "%.1f s" % (gap / 1000.0)
        self.items.append(CoverageItem(
            kind="recording_boundary", severity="info" if gap is not None else "warning",
            detail="The recording continues in %s (pause between the files: %s)."
                   % (video.name, gap_text), frame=previous.end, end=run.start))
        if self.current is None:
            return
        if gap is None:
            self.current.attempt.flag("continues across two recording files", "medium")
        elif gap > self.rules.max_gap_ms:
            self.finish("open", "recording_ended")


def next_level_opened(attempts: Sequence[Attempt]) -> List[Attempt]:
    """The attempts without a result screen that ended because play of exactly the next level
    began. The new number must be a read label of an attempt of its own (not a short stretch),
    and the old level must not come right after it, unless the new one was won: the new number
    may then be a misread, whatever ended its attempt (a fail, a menu, another number)."""
    opened = []
    for number, attempt in enumerate(attempts[:-1]):
        following = attempts[number + 1]
        after = attempts[number + 2] if number + 2 < len(attempts) else None
        if attempt.end_reason not in ("level_changed", "next_level_opened") or \
                attempt.level is None or following.level_source != "label" or \
                following.level != attempt.level + 1:
            continue
        if following.result != "win" and after is not None and after.level == attempt.level:
            continue
        opened.append(attempt)
    return opened


def _total_ms(attempt: Attempt, videos: Dict[str, VideoInfo]) -> int:
    """Time from the first play line to the result (or to the end of the last play line)."""
    if attempt.result_frame is not None:
        return attempt.result_frame.session_ms - attempt.start.session_ms
    return attempt.end.session_ms - attempt.start.session_ms + _line_ms(attempt, videos)


def _line_ms(attempt: Attempt, videos: Dict[str, VideoInfo]) -> int:
    return videos[attempt.end.video].step_ms if attempt.end.video in videos else 0


def assign_levels(attempts: Sequence[Attempt], rules: Rules) -> List[CoverageItem]:
    """T8: levels for attempts without a label, and try numbers per level."""
    items: List[CoverageItem] = []
    any_label = False
    wins = 0
    doubtful = False
    previous: Optional[Attempt] = None
    for attempt in attempts:
        if attempt.level is not None:
            any_label = True
            doubtful = False
        else:
            if any_label and previous is not None and previous.level is not None:
                attempt.level = previous.level + (1 if previous.result == "win" else 0)
                attempt.level_source = "carried"
            else:
                attempt.level = rules.level.first_level + wins
                attempt.level_source = "counted"
            attempt.flag("the level number was not shown; level %d was assumed" % attempt.level,
                         "low" if doubtful else "medium")
            items.append(CoverageItem(
                kind="level_assumed", severity="warning",
                detail="Attempt %d shows no level number; it was taken as level %d (%s)."
                       % (attempt.index, attempt.level,
                          "carried from the attempt before" if attempt.level_source == "carried"
                          else "counted from the wins so far"),
                frame=attempt.start, end=attempt.end, level=attempt.level,
                attempt_index=attempt.index))
        if attempt.result in ("unknown", "open"):
            doubtful = True
        if attempt.result == "win":
            wins += 1
        previous = attempt
    tries: Counter = Counter()
    for attempt in attempts:
        tries[attempt.level] += 1
        attempt.try_number = tries[attempt.level]
    return items


def set_windows(attempts: Sequence[Attempt], runs: Sequence[ScreenRun]) -> None:
    """Each attempt's window starts after the last result or menu run before its first play.

    Difficulty banners, pre-level boosters and tutorial popups shown before play belong to
    the attempt through this window. A win taken from the next level opening has no result
    run: there the next window starts after the last play run of the won attempt.
    """
    won_end = None
    for attempt in attempts:
        start = runs[0].start if runs else attempt.start
        for run, following in zip(runs, runs[1:]):
            if run.start.session_ms >= attempt.start.session_ms:
                break
            if run.role in RESULT_ROLES or run.role == "menu" or run.end == won_end:
                start = following.start
        attempt.window_start = start
        won_end = attempt.end if attempt.end_reason == "next_level_opened" else None


def build_timeline(scan: ScanData, rules: Rules) -> Timeline:
    """Smooth the classified frames and build screen runs and attempts (frames must be
    classified first, see classify.classify_frames)."""
    corrections, items = smooth(scan.frames, rules)
    runs = screen_runs(scan.frames, rules)
    if rules.level.none:
        # A game without levels: the time on play screens is play time, but there are no
        # attempts to build (they would all be "level 1, try N").
        return Timeline(runs=runs, attempts=[], corrections=corrections, items=items)
    builder = _AttemptBuilder(runs, stretches(scan.frames), scan.videos, rules)
    attempts = builder.build()
    items += builder.items
    items += assign_levels(attempts, rules)
    items += flag_cut_at_start(attempts, runs)
    set_windows(attempts, runs)
    return Timeline(runs=runs, attempts=attempts, corrections=corrections, items=items)


def flag_cut_at_start(attempts: Sequence[Attempt], runs: Sequence[ScreenRun]
                      ) -> List[CoverageItem]:
    """A recording that starts in the middle of a level shows only the end of its first
    attempt: its play time is incomplete. Mark it, the same way an attempt cut off by the end
    of the recording is marked "open"."""
    if not attempts or not runs or runs[0].role not in ("play", "overlay", "continue"):
        return []
    first = attempts[0]
    if first.start.session_ms > runs[0].start.session_ms or first.play_ms == 0:
        return []
    first.flag("the recording starts in the middle of this attempt, so its play time and "
               "start are incomplete", "medium")
    return [CoverageItem(
        kind="attempt_cut_by_recording", severity="warning",
        detail="The recording starts in the middle of attempt %d (level %s): only the last %.1f s "
               "of its play are in the recording." % (first.index, first.level,
                                                     first.play_ms / 1000.0),
        frame=first.start, end=first.end, level=first.level, attempt_index=first.index)]
