"""What each frame shows on its own: its screen and its level number.

This is the observation step. Every frame is judged alone, with the rules file; mistakes of
single frames (a label covered for a moment, a banner read wrongly) are corrected later by
the timeline's state machine, which can see the frames around it.
"""
from typing import List, Optional, Sequence, Tuple

from .model import Frame, Text
from .numbers import repair_number_tokens
from .rules import Rules, ScreenRule


def usable_texts(frame: Frame, rules: Rules) -> List[Text]:
    """The texts of a frame that are confident enough to act on (rules key "min_conf")."""
    return [text for text in frame.texts if text.conf >= rules.min_conf]


def texts_in_box(texts: Sequence[Text], box: Optional[Sequence[float]]) -> List[Text]:
    """The texts whose centre lies in `box` (all of them when there is no box)."""
    if box is None:
        return list(texts)
    return [text for text in texts if text.inside(box)]


def read_level(texts: Sequence[Text], rules: Rules) -> Tuple[Optional[int], bool]:
    """The level number shown on a frame, and whether look-alike letters had to be repaired.

    The label is matched on the text as written first ("Level 12"), and only then on the text
    with look-alike letters in number-like words replaced ("Level 1O" -> "Level 10").
    """
    rule = rules.level
    if rule.pattern is None:
        return None, False
    candidates = texts_in_box(texts, rule.box)
    for repaired in (False, True):
        for text in candidates:
            if text.clipped and rule.pattern.anchored:
                continue
            content = repair_number_tokens(text.s) if repaired else text.s
            match = rule.pattern.regex.search(content.strip())
            if match is None:
                continue
            try:
                return int(match.group(1)), repaired
            except (IndexError, ValueError):
                continue
    return None, False


def screen_matches(rule: ScreenRule, texts: Sequence[Text]) -> bool:
    """True when a screen rule matches the texts of a frame (any pattern, or all with "all")."""
    inside = texts_in_box(texts, rule.box)
    if not rule.text:
        return False
    hits = [pattern.found_in(inside) for pattern in rule.text]
    return all(hits) if rule.match_all else any(hits)


def classify_frame(frame: Frame, rules: Rules) -> None:
    """Set a frame's observed screen and level. The first matching screen rule wins.

    A frame with a read error gets the default screen: it shows nothing we can trust.
    """
    texts = usable_texts(frame, rules)
    level, repaired = read_level(texts, rules)
    frame.observed_level = level
    frame.level_repaired = repaired
    if frame.error:
        frame.observed_screen = rules.default
        return
    for rule in rules.screens:
        if rule.only_without_level and level is not None:
            continue
        if screen_matches(rule, texts):
            frame.observed_screen = rule.name
            return
    frame.observed_screen = rules.default_with_level if level is not None else rules.default


def classify_frames(frames: Sequence[Frame], rules: Rules) -> None:
    """Classify every frame on its own, and start the final answer from the observation."""
    for frame in frames:
        classify_frame(frame, rules)
        frame.screen = frame.observed_screen
        frame.level = frame.observed_level
