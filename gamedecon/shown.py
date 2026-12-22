"""What the shared outputs may quote of the text that was on screen.

A phone notification can cover a counter or fill a screen that no rule knows. Its text says
nothing about the game, and it is private: it must not end up in the coverage report, the
workbook or the counter table. Short texts are quoted, because they show what the rules have
to deal with ("500,00", "MAX"); longer ones are only described. The full text of every frame
stays in ocr.jsonl and frames.csv, which are raw data and not for sharing.
"""
import re
from typing import Iterable, Optional

from .numbers import text_of_value

NOT_A_NUMBER = "a text that is not a number"
LONGER_TEXT = "a longer text"
JOINER = " | "                 # between the texts of one counter box (counters.py)
SHORT_WITH_DIGITS = 12         # characters of a text in a counter box that is quoted as it is
SHORT_WITHOUT_DIGITS = 6
SHORT_ON_SCREEN = 24           # characters of a text on an unrecognised screen that is quoted
HIDDEN_WORDS = "…"

_WORD = re.compile(r"[^\W\d_]{3,}")    # three letters in a row; "Th 59m 44s" has none
_DIGIT = re.compile(r"\d")
_ADDRESS = re.compile(r"\w@\w")        # an e-mail address; a lone "@" is a misread icon


def _is_short(text: str) -> bool:
    limit = SHORT_WITH_DIGITS if _DIGIT.search(text) else SHORT_WITHOUT_DIGITS
    return len(text) <= limit


def _has_words(text: str) -> bool:
    return bool(_WORD.search(text) or _ADDRESS.search(text))


def counter_text(raw: str, value: Optional[float] = None) -> str:
    """The text of a counter box as the outputs may show it.

    Texts without words ("1h 5m 47s", "38.25K/100K") always stay. Texts with words stay when
    everything in the box is short. Otherwise they become "a text that is not a number"; of a
    text that gave the counter its `value` only the part that reads as this value stays."""
    texts = raw.split(JOINER)
    if all(_is_short(text) and not _ADDRESS.search(text) or not _has_words(text)
           for text in texts):
        return raw
    if value is not None:
        part = text_of_value(raw, value)
        if not part:
            return HIDDEN_WORDS
        before = "" if raw.startswith(part) else HIDDEN_WORDS + " "
        return before + part + ("" if raw.endswith(part) else " " + HIDDEN_WORDS)
    shown = []
    for text in texts:
        part = "(%s)" % NOT_A_NUMBER if _has_words(text) else text
        if part not in shown:
            shown.append(part)
    return NOT_A_NUMBER if len(shown) == 1 else JOINER.join(shown)


def quoted_counter_text(raw: str) -> str:
    """`counter_text` for use in a sentence: in quotes when it is the text itself."""
    shown = counter_text(raw)
    return shown if shown == NOT_A_NUMBER else '"%s"' % shown


def quoted_screen_texts(texts: Iterable[str]) -> str:
    """Several texts of a screen for use in a sentence, each kind of answer once."""
    quoted = [quoted_screen_text(text) for text in texts]
    return ", ".join(sorted(set(quoted), key=quoted.index)) or "no text"


def quoted_screen_text(text: str) -> str:
    """One text of an unrecognised screen, in quotes, or "a longer text"."""
    if len(text) > SHORT_ON_SCREEN or "@" in text:
        return LONGER_TEXT
    return '"%s"' % text
