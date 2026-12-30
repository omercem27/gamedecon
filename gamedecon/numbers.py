"""Reading numbers and timers from recognised text.

Text recognition is good but not perfect: it reads "1,250" as "1,25O", drops a comma, or
returns a Cyrillic letter that looks like a Latin one. A wrong number that looks right is the
worst thing GameDecon can produce, so this module follows one rule above all others:

    A number is accepted only when it uses a whole token. Anything else is "unparsed",
    never a number made from part of a token.

How a text is read:

1. The text is split into words. A word is number-like when it has at least one digit and
   every other character is a separator, a declared suffix (K, M, ...) or a letter that
   looks like a digit. Number-like words next to each other form one token ("1 250").
2. The token is tried as written. Only if that fails are the look-alike letters replaced
   by digits and the token tried again; the result then has status "repaired".
3. Without a suffix, every ".", "," or space between digits is a grouping mark and must be
   followed by exactly three digits ("1.250" = "1,250" = 1250; "12.5" is unparsed, because
   it is most likely a number that lost its suffix). With a K or M suffix the last
   separator is the decimal mark ("12.5K" = 12500) and `resolution` says how coarsely the
   screen rounded the real value (100 for "12.5K").

Timers are read the same way, as "m:ss" (also "h:mm:ss") or as plain seconds. The separator
of a timer may be read as ":", ".", ";" or a space. A clock with unit letters ("1h 5m 47s") is
unparsed when the word next to it looks like a misread part of it ("Th 59m 44s").

Note for maintainers: this file is called numbers.py, like a module of the standard library.
That is harmless as long as Python is started from the repository root (`python3 -m
gamedecon`, `python3 -m unittest discover -s tests`), which is the only supported way.
"""
import re
from dataclasses import dataclass
from typing import Callable, List, Match, Optional, Pattern, Sequence, Tuple

# Letters and signs that text recognition confuses with digits, and the digit each stands
# for. The list is the one in docs/DESIGN_RULES.md ("Number recognition").
LOOKALIKE_DIGITS = {
    "O": "0", "o": "0", "D": "0", "Q": "0",
    "I": "1", "l": "1", "|": "1",
    "Z": "2",
    "S": "5",
    "B": "8",
}

# Cyrillic letters that look exactly like Latin ones. Apple's Vision sometimes returns them
# even when only English is requested (measured in the OCR probe: U+0445 for "x").
CYRILLIC_TO_LATIN = {
    "А": "A", "а": "a", "В": "B", "Е": "E", "е": "e",
    "К": "K", "М": "M", "Н": "H", "О": "O", "о": "o",
    "Р": "P", "р": "p", "С": "C", "с": "c", "Т": "T",
    "Х": "X", "х": "x", "у": "y", "І": "I", "і": "i",
    "Ѕ": "S", "ѕ": "s", "Ј": "J", "ј": "j",
}
_CYRILLIC_TABLE = str.maketrans(CYRILLIC_TO_LATIN)

# What a suffix multiplies the number by. A counter declares which of these it may show.
SUFFIX_MULTIPLIERS = {"K": 10 ** 3, "M": 10 ** 6, "B": 10 ** 9, "T": 10 ** 12}
# Suffix letters are matched as written: "K" and "M" as the product brief names them ("12.5K",
# "1M"), and a lower-case "k". A lower-case "m" is left out on purpose: next to a number it is
# usually minutes ("24m" on a refill timer), not millions. A game that writes "1.5m" for
# millions declares "KMkm".
DEFAULT_SUFFIXES = "KMk"

GROUP_SIZE = 3  # thousands are written in groups of three digits ("1,250,000")
SECONDS_PER_MINUTE = 60
SECONDS_PER_HOUR = 3600
TIMER_FORMATS = ("m:ss", "seconds", "h:m:s")
# "h:m:s": clocks written with unit letters, "0h:14m:30s", "14m 30s", "45s".
_UNIT_DIGIT = "[0-9OoIl]"
_UNIT_CLOCK = re.compile(
    r"(?<![\w])(?:(%s{1,3})\s*h\s*[:.]?\s*)?(?:(%s{1,2})\s*m\s*[:.]?\s*)?(?:(%s{1,2})\s*s)?(?![\w])"
    % (_UNIT_DIGIT, _UNIT_DIGIT, _UNIT_DIGIT))
# The word right before or after such a clock ("Th 59m 44s", "1h 5im 47s"), with nothing but
# spaces or a clock separator between.
_WORD_BEFORE = re.compile(r"(\w+)['’]?[\s:.]*$")
_WORD_AFTER = re.compile(r"['’]?[\s:.]*(\w+)")

_DIGITS = "0123456789"
_GROUPING_MARKS = "., "      # between the digit groups of a number
_DECIMAL_MARKS = ".,"        # before the fraction of a number without a suffix
_TIMER_SEPARATORS = ":.; "   # between the parts of a clock; ":" is often misread
_WORD_SEPARATORS = ".,:;"    # what may stand between digits inside one word


def _character_class(characters: str) -> str:
    """Return a regular expression class that matches any one of `characters`."""
    return "[" + re.escape(characters) + "]"


# The regular expression source for one number-like token, for use inside rule patterns
# through the placeholder "{number}". One word is digits and look-alike letters with single
# separators between them and an optional suffix; it needs at least one real digit and
# never stops in the middle of a longer word. Further such words may follow after single
# spaces. "(?-i:" keeps the token case-sensitive inside the case-insensitive rule patterns:
# "S" is a look-alike of 5, "s" is not.
_LOOKALIKE_LETTERS = "".join(sorted(LOOKALIKE_DIGITS))
_SUFFIX_LETTERS = "".join(sorted(SUFFIX_MULTIPLIERS))
_TOKEN_CHARACTER = _character_class(_DIGITS + _LOOKALIKE_LETTERS)
_TOKEN_WORD = (
    "(?=" + _character_class(_LOOKALIKE_LETTERS + _WORD_SEPARATORS) + "*[0-9])"
    + _TOKEN_CHARACTER
    + "(?:" + _character_class(_WORD_SEPARATORS) + "?" + _TOKEN_CHARACTER + ")*"
    + _character_class(_SUFFIX_LETTERS + _SUFFIX_LETTERS.lower()) + "?"
    + r"(?!\w)"
)
NUMBER_TOKEN = "(?-i:" + _TOKEN_WORD + "(?: " + _TOKEN_WORD + ")*)"
NUMBER_PLACEHOLDER = "{number}"

_MARK = _character_class(_GROUPING_MARKS)
_NUMBER_SHAPE = re.compile(r"\d+(?:" + _MARK + r"\d+)*")
_CLOCK_SEPARATOR = _character_class(_TIMER_SEPARATORS)
# A number inside any text: it starts a word, or follows the "x" of a count ("x3").
_NUMBER_IN_TEXT = re.compile(r"(?<![^\WxX])" + NUMBER_TOKEN)
_TOTAL_AFTER = re.compile("/" + NUMBER_TOKEN)
_MINUTES_SECONDS = re.compile(r"(\d+)" + _CLOCK_SEPARATOR + r"(\d\d)")
_HOURS_MINUTES_SECONDS = re.compile(
    r"(\d+)" + _CLOCK_SEPARATOR + r"(\d\d)" + _CLOCK_SEPARATOR + r"(\d\d)")

# A token parser returns (value, resolution), or None when the token is not a valid number.
_TokenParser = Callable[[str], Optional[Tuple[float, float]]]


@dataclass(frozen=True)
class ParsedNumber:
    """What reading one text gave.

    `status` is "ok" (read as written), "repaired" (read after replacing look-alike
    letters), "unparsed" (text was there but no whole token is a valid number) or "missing"
    (the text was empty). `value` is None unless the status is ok or repaired. `resolution`
    is the smallest step the text can show (1 for "1250", 100 for "12.5K"). `token` is the
    part of the text that was taken for the number, as written, so callers can record it
    ("" when nothing number-like was found).
    """
    value: Optional[float]
    status: str
    resolution: float = 1.0
    token: str = ""


def compile_pattern(source: str) -> Pattern[str]:
    """Compile a pattern from the rules file: case-insensitive, with "{number}" expanded.

    Every rule pattern goes through this one function so they all behave the same. Rule
    authors write `x\\s*({number})` instead of their own digit pattern; the capture then
    always covers the whole token, look-alike letters included. Raises `re.error` for an
    invalid pattern.
    """
    return re.compile(source.replace(NUMBER_PLACEHOLDER, NUMBER_TOKEN), re.IGNORECASE)


def fold_cyrillic_lookalikes(text: str) -> str:
    """Replace Cyrillic letters that look exactly like Latin ones by the Latin letter."""
    return text.translate(_CYRILLIC_TABLE)


def is_number_like(word: str, suffixes: str = DEFAULT_SUFFIXES) -> bool:
    """True when `word` could be a number: it has a digit and nothing foreign to a number.

    Every character other than a digit must be a separator, a look-alike letter, or one of
    the declared `suffixes` at the very end.
    """
    mantissa, _ = _split_suffix(word, suffixes)
    if not any(character in _DIGITS for character in mantissa):
        return False
    for character in mantissa:
        is_digit_or_lookalike = character in _DIGITS or character in LOOKALIKE_DIGITS
        if not is_digit_or_lookalike and character not in _WORD_SEPARATORS:
            return False
    return True


def repair_lookalikes(token: str, suffixes: str = "") -> str:
    """Replace the look-alike letters of a token by digits, keeping a declared suffix."""
    mantissa, _ = _split_suffix(token, suffixes)
    suffix = token[len(mantissa):]
    repaired = "".join(LOOKALIKE_DIGITS.get(character, character) for character in mantissa)
    return repaired + suffix


def repair_number_tokens(text: str) -> str:
    """Repair the look-alike letters inside the number-like words of `text`.

    Words that are not number-like stay exactly as they are ("Level 1O" becomes "Level 10";
    the "l" of "Level" is untouched). The level label uses this for its second try.
    """
    return re.sub(r"\S+", _repaired_word, text)


def _repaired_word(match: Match[str]) -> str:
    """Return one word of a text, repaired when it is number-like."""
    word = match.group(0)
    folded = fold_cyrillic_lookalikes(word)
    if is_number_like(folded, suffixes=""):
        return repair_lookalikes(folded)
    return word


def parse_number(text: str, pattern: Optional[Pattern[str]] = None, decimals: bool = False,
                 suffixes: str = DEFAULT_SUFFIXES, decimal_marks: str = "") -> ParsedNumber:
    """Read one number (a currency balance, a move count, a booster count) from `text`.

    Without `pattern` the first number-like token of the text is the number. With a
    `pattern` (from `compile_pattern`) its first group locates the number. The group must
    capture the whole token: when more of the number lies directly outside the match, the
    reading is "unparsed". `decimals` allows a decimal mark without a suffix ("12.5");
    `suffixes` lists the suffix letters the counter may show; `decimal_marks` the marks known
    to stand before a fraction even when three digits follow ("0.125"; only `track` uses it).
    """
    def parse_token(token: str) -> Optional[Tuple[float, float]]:
        return _parse_number_token(token, decimals, suffixes, decimal_marks)

    return _read_text(text, pattern, suffixes, parse_token)


def parse_timer(text: str, pattern: Optional[Pattern[str]] = None, timer_format: str = "",
                decimals: bool = False) -> ParsedNumber:
    """Read a timer from `text` and return its value in seconds.

    `timer_format` is "m:ss" (also reads "h:mm:ss"), "seconds", or "" to decide per text: a
    token that reads as a clock is one, anything else is plain seconds. Declare the format
    when you know it: in "m:ss" a token without a separator is rejected, because "130" may
    be "1:30" with the colon lost.
    """
    if timer_format and timer_format not in TIMER_FORMATS:
        raise ValueError("timer_format must be one of %s or empty, not %r"
                         % (", ".join(TIMER_FORMATS), timer_format))
    if timer_format == "h:m:s":
        return _parse_unit_clock(text, pattern)

    def parse_token(token: str) -> Optional[Tuple[float, float]]:
        return _parse_timer_token(token, timer_format, decimals)

    return _read_text(text, pattern, "", parse_token)


def _parse_unit_clock(text: str, pattern: Optional[Pattern[str]]) -> ParsedNumber:
    """Read "0h:14m:30s" as 870 seconds. Only with the format "h:m:s", so that "24m" on any
    other counter is never taken as a time. Letters read for digits ("Oh:4m:2s") are repaired."""
    cleaned = " ".join(fold_cyrillic_lookalikes(text).split())
    before = after = ""
    if not cleaned:
        return ParsedNumber(None, "missing")
    if pattern is not None:
        match = pattern.search(cleaned)
        if match is None or not (match.group(1) or "").strip():
            return ParsedNumber(None, "unparsed")
        # Where the group reaches the edge of the match, the text beyond it may continue the
        # clock; what the pattern itself matched around the group is the author's business.
        before = cleaned[:match.start(1)] if match.start(1) == match.start() else ""
        after = cleaned[match.end(1):] if match.end(1) == match.end() else ""
        cleaned = match.group(1)
    for match in _UNIT_CLOCK.finditer(cleaned):
        parts = match.groups()
        if not any(parts):
            continue
        exact = pattern is not None and match.group(0).strip() == cleaned.strip()
        is_cut = _exact_clock_is_cut if exact else _clock_is_cut
        if is_cut(before + cleaned[:match.start()], parts, cleaned[match.end():] + after):
            return ParsedNumber(None, "unparsed", token=match.group(0).strip())
        raw = "".join(part or "" for part in parts)
        digits = [None if part is None else int(repair_lookalikes(part)) for part in parts]
        seconds = (digits[0] or 0) * SECONDS_PER_HOUR + (digits[1] or 0) * SECONDS_PER_MINUTE \
            + (digits[2] or 0)
        status = "ok" if raw.isdigit() else "repaired"
        return ParsedNumber(float(seconds), status, 1.0, match.group(0))
    return ParsedNumber(None, "unparsed")


def _clock_is_cut(before: str, parts: Sequence[Optional[str]], after: str) -> bool:
    """True when the word right before or after a unit clock is most likely a misread part of
    it: "Th 59m 44s" and "1h 5im 47s" would lose the hour or the minutes without a sign of it.
    What the lost part said is not guessed. Such a word holds a digit, is a single letter, or
    is at most three letters ending in a unit that the clock lacks on that side ("Th", "Tm").
    Any other word ("in 1h 5m", "5m left") is no part of the clock. After the seconds a clock
    is complete."""
    larger, smaller = _missing_units(parts)
    for word, missing in ((_WORD_BEFORE.search(before), larger),
                          (_WORD_AFTER.match(after) if smaller else None, smaller)):
        if word is None:
            continue
        letters = word.group(1)
        if any(character.isdigit() for character in letters):
            return True
        if missing and (len(letters) == 1 or len(letters) <= 3 and letters[-1] in missing):
            return True
    return False


def _exact_clock_is_cut(before: str, parts: Sequence[Optional[str]], after: str) -> bool:
    """`_clock_is_cut` for a clock that is all the rule's pattern captured. Its author chose the
    clock on a text that may hold other numbers ("Day 3 5h 10m", "5h 10m 3/5"), so a number next
    to it is no doubt as such. Lost hours still are: without hours the text before is judged as
    strictly as ever. With hours only a digit that touches them or a day count is a doubt, and
    after the clock only a digit that touches it, what still ends in a missing unit ("5im",
    "5 47s", "lls", "Tm"), and after bare hours a number that ends the text ("1h 5")."""
    larger, smaller = _missing_units(parts)
    if larger:
        if _clock_is_cut(before, parts, ""):
            return True
    elif re.search(r"\d(?:[.'’]?|\s*d['’]?[\s:.]*)$", before):
        return True
    if not smaller:
        return False
    lost = r"(?:\w{1,3}[\s:.]+)?(?:\w*\d\w*|%s{1,2}\s*)[%s]\b" % (_UNIT_DIGIT, smaller)
    if "m" in smaller:
        lost += r"|\w{0,2}m\b|\d{1,2}$"
    return re.match(r"\d|['’]?[\s:.]*(?:%s)" % lost, after) is not None


def _missing_units(parts: Sequence[Optional[str]]) -> Tuple[str, str]:
    """The units (of "hms") that a clock lacks before its first and after its last part."""
    units = [unit for unit, part in zip("hms", parts) if part is not None]
    return "hms"[:"hms".index(units[0])], "hms"["hms".index(units[-1]) + 1:]


def text_of_value(text: str, value: float) -> str:
    """The part of `text` that reads as `value`, as written, with the total of a "6/60"; "" when
    no part does. For showing a value without the rest of the text; the value itself is read
    with the counter's rules."""
    cleaned = " ".join(text.split())
    folded = fold_cyrillic_lookalikes(cleaned)
    spans = [match.span() for match in _UNIT_CLOCK.finditer(folded) if any(match.groups())]
    numbers = [match.span() for match in _NUMBER_IN_TEXT.finditer(folded)]
    spans += numbers
    # "3 1200" is one token, but a pattern may have taken one word of it.
    spans += [(start + word.start(), start + word.end()) for start, end in numbers
              for word in re.finditer(r"\S+", folded[start:end])]
    suffixes = "".join(SUFFIX_MULTIPLIERS) + "".join(SUFFIX_MULTIPLIERS).lower()
    for start, end in spans:
        part = cleaned[start:end].strip()
        if value in (parse_number(part, suffixes=suffixes).value,
                     parse_number(part, decimals=True, suffixes=suffixes).value,
                     parse_timer(part).value, parse_timer(part, timer_format="h:m:s").value):
            total = _TOTAL_AFTER.match(folded, end)
            return part + (cleaned[end:total.end()] if total else "")
    return ""


def _read_text(text: str, pattern: Optional[Pattern[str]], suffixes: str,
               parse_token: _TokenParser) -> ParsedNumber:
    """Locate the token in `text`, then read it as written and, if needed, repaired."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return ParsedNumber(None, "missing")
    if pattern is None:
        token = _first_number_like_token(cleaned, suffixes)
        whole = bool(token)
        if whole:
            # "500 O": the "O" is most likely a "0" of the same number.
            whole = not _continues_after(cleaned, cleaned.index(token) + len(token), suffixes)
    else:
        token, whole = _captured_token(cleaned, pattern, suffixes)
    if not whole:
        return ParsedNumber(None, "unparsed", token=token)
    return _read_token(token, suffixes, parse_token)


def _read_token(token: str, suffixes: str, parse_token: _TokenParser) -> ParsedNumber:
    """Try the token as written; only when that fails, repair look-alikes and try again."""
    as_written = fold_cyrillic_lookalikes(token)
    parsed = parse_token(as_written)
    if parsed is not None:
        return ParsedNumber(parsed[0], "ok", parsed[1], token)
    repaired = repair_lookalikes(as_written, suffixes)
    if repaired != as_written:
        parsed = parse_token(repaired)
        if parsed is not None:
            return ParsedNumber(parsed[0], "repaired", parsed[1], token)
    return ParsedNumber(None, "unparsed", token=token)


def _first_number_like_token(text: str, suffixes: str) -> str:
    """Return the first run of adjacent number-like words, as written ("" when none).

    Adjacent number-like words are one token because a space can be a grouping mark
    ("1 250") or a misread separator ("1 30" for "1:30"). Taking only the first word would
    cut such numbers short.
    """
    run: List[str] = []
    for word in text.split(" "):
        if is_number_like(fold_cyrillic_lookalikes(word), suffixes):
            run.append(word)
        elif run:
            break
    return " ".join(run)


def _captured_token(text: str, pattern: Pattern[str], suffixes: str) -> Tuple[str, bool]:
    """Find the token a rule pattern captures. Returns (token, captured whole).

    The pattern is tried on the text as written and then with Cyrillic look-alikes folded
    to Latin (so "x3" is found when the "x" came back as U+0445). The first match of a
    text decides: a capture that leaves part of the number outside is not whole.
    """
    partial = ""
    folded = fold_cyrillic_lookalikes(text)
    candidates = [text] if folded == text else [text, folded]
    for candidate in candidates:
        match = pattern.search(candidate)
        if match is None or not (match.group(1) or "").strip():
            continue
        token = match.group(1).strip()
        if _capture_is_whole(candidate, match, suffixes):
            return token, True
        partial = partial or token
    return partial, False


def _capture_is_whole(text: str, match: Match[str], suffixes: str) -> bool:
    """True when the first group of `match` does not cut a number in two.

    Characters the pattern itself matched around the group are the rule author's business
    ("x" before a booster count, "s" after seconds). Where the group reaches the edge of
    the match, the text beyond that edge must not continue the number.
    """
    group_start, group_end = match.span(1)
    if group_start == match.start() and _continues_before(text, group_start, suffixes):
        return False
    if group_end == match.end() and _continues_after(text, group_end, suffixes):
        return False
    return True


def _is_glued_character(character: str) -> bool:
    """True for a character that, right next to a capture, belongs to the same token."""
    return (character.isalnum() or character in _WORD_SEPARATORS
            or character in LOOKALIKE_DIGITS)


def _continues_after(text: str, end: int, suffixes: str) -> bool:
    """True when the text right after position `end` continues the number before it."""
    rest = text[end:]
    if not rest:
        return False
    if _is_glued_character(rest[0]):
        return True
    if rest[0] != " ":
        return False
    next_word = fold_cyrillic_lookalikes(rest[1:].split(" ", 1)[0])
    return is_number_like(next_word, suffixes) or _is_lookalike_word(next_word)


def _is_lookalike_word(word: str) -> bool:
    """True for a short word made only of letters that look like digits ("O" in "500 O"):
    most likely the end of the number, split off by a space."""
    return 0 < len(word) <= 3 and all(character in LOOKALIKE_DIGITS for character in word)


def _continues_before(text: str, start: int, suffixes: str) -> bool:
    """True when the text right before position `start` belongs to the number after it."""
    head = text[:start]
    if not head:
        return False
    if _is_glued_character(head[-1]):
        return True
    if head[-1] != " ":
        return False
    previous_word = head[:-1].rsplit(" ", 1)[-1]
    return is_number_like(fold_cyrillic_lookalikes(previous_word), suffixes)


def _split_suffix(token: str, suffixes: str) -> Tuple[str, int]:
    """Split "12.5K" into ("12.5", 1000). Without a declared suffix: (token, 0)."""
    if len(token) < 2:
        return token, 0
    letter = token[-1]
    if letter in suffixes and letter.upper() in SUFFIX_MULTIPLIERS:
        return token[:-1], SUFFIX_MULTIPLIERS[letter.upper()]
    return token, 0


def _parse_number_token(token: str, decimals: bool, suffixes: str,
                        decimal_marks: str = "") -> Optional[Tuple[float, float]]:
    """Read a whole token as a number. Returns (value, resolution) or None."""
    mantissa, multiplier = _split_suffix(token, suffixes)
    if multiplier:
        return _parse_suffixed_number(mantissa, multiplier)
    return _parse_plain_number(token, decimals, decimal_marks)


def _digit_groups(text: str) -> Optional[Tuple[List[str], List[str]]]:
    """Split "1,250.5" into (["1", "250", "5"], [",", "."]).

    Returns None when the text is not digits joined by single separators.
    """
    if not _NUMBER_SHAPE.fullmatch(text):
        return None
    return re.split(_MARK, text), re.findall(_MARK, text)


def _grouped_integer(groups: List[str]) -> Optional[int]:
    """Join digit groups split by grouping marks; None when a later group is not three digits."""
    for group in groups[1:]:
        if len(group) != GROUP_SIZE:
            return None
    return int("".join(groups))


def _with_fraction(groups: List[str], multiplier: int) -> Optional[Tuple[float, float]]:
    """Read digit groups whose last group is the fraction (["12", "5"] times 1000 = 12500)."""
    whole = _grouped_integer(groups[:-1])
    if whole is None:
        return None
    fraction = groups[-1]
    scale = 10 ** len(fraction)
    value = (whole * scale + int(fraction)) * multiplier / scale
    return value, multiplier / scale


def _parse_plain_number(text: str, decimals: bool, decimal_marks: str = ""
                        ) -> Optional[Tuple[float, float]]:
    """Read a number without a suffix: separators are grouping marks.

    With `decimals`, a final "." or "," that is not followed by exactly three digits is the
    decimal mark ("12.5", "1,250.75"); followed by three digits it stays a grouping mark, unless
    it is one of the `decimal_marks`.
    """
    split = _digit_groups(text)
    if split is None:
        return None
    groups, marks = split
    ends_with_decimal_mark = bool(marks) and marks[-1] in _DECIMAL_MARKS
    if decimals and ends_with_decimal_mark and (len(groups[-1]) != GROUP_SIZE
                                                or marks[-1] in decimal_marks):
        return _with_fraction(groups, 1)
    whole = _grouped_integer(groups)
    if whole is None:
        return None
    return float(whole), 1.0


def _parse_suffixed_number(mantissa: str, multiplier: int) -> Optional[Tuple[float, float]]:
    """Read the part before a K or M suffix: the last separator is the decimal mark."""
    split = _digit_groups(mantissa)
    if split is None:
        return None
    groups, marks = split
    if not marks:
        return float(int(mantissa) * multiplier), float(multiplier)
    return _with_fraction(groups, multiplier)


def _parse_timer_token(token: str, timer_format: str,
                       decimals: bool) -> Optional[Tuple[float, float]]:
    """Read a whole token as a timer in seconds. Returns (seconds, resolution) or None."""
    if timer_format == "seconds":
        return _parse_plain_number(token, decimals)
    clock = _parse_clock(token)
    if timer_format == "m:ss" or clock is not None:
        return clock
    return _parse_plain_number(token, decimals)


def _parse_clock(token: str) -> Optional[Tuple[float, float]]:
    """Read "m:ss" or "h:mm:ss" (separator ":", ".", ";" or a space) as seconds."""
    match = _MINUTES_SECONDS.fullmatch(token)
    if match:
        minutes, seconds = int(match.group(1)), int(match.group(2))
        if seconds >= SECONDS_PER_MINUTE:
            return None
        return float(minutes * SECONDS_PER_MINUTE + seconds), 1.0
    match = _HOURS_MINUTES_SECONDS.fullmatch(token)
    if match:
        hours, minutes, seconds = (int(part) for part in match.groups())
        if minutes >= SECONDS_PER_MINUTE or seconds >= SECONDS_PER_MINUTE:
            return None
        return float(hours * SECONDS_PER_HOUR + minutes * SECONDS_PER_MINUTE + seconds), 1.0
    return None
