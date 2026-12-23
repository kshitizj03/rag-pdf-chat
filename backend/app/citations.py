"""Check the quotes, sums and numbers of an answer while it streams."""

import ast
import operator
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache

from app.search import Hit

MAX_PIECES = 10
MAX_QUOTE = 600
MAX_MARKER = 700
MAX_SUM = 100
MAX_SUMS = 40  # tries in one sentence, each of which reads the sentence again

DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
SAME = {
    **dict.fromkeys("‘’‚‛`´′", "'"),
    **dict.fromkeys("“”„‟″", '"'),
    **dict.fromkeys(DASHES, "-"),
    **dict.fromkeys("\u00ad\u200b\u200c\u200d\u2060\ufeff", ""),  # invisible
}
LINE_HYPHEN = "\u00ad"  # in a plain text: the hyphen of a word that a line's end may have broken
BROKEN_WORD = re.compile(r"(?<=[^\W\d_])[-\u2010\u2011\u00ad](?=[^\S\n]*+\n\s*+[^\W\d_])")


def _in_word(c: str) -> bool:
    return unicodedata.category(c)[0] in "LMN"  # letters, their accents and numbers


def _plain(text: str) -> tuple[str, list[int], list[int]]:
    """The text without whitespace and typographic differences, with each character's original
    position and line. One space stays where it separates words or numbers: "now here" isn't
    "nowhere", and the cells of a table row don't join into a number."""
    chars, at, lines, line, space = [], [], [], 0, False
    line_hyphens = {m.start() for m in BROKEN_WORD.finditer(text)}
    for position, original in enumerate(text):
        line += original == "\n"
        if position in line_hyphens:
            plain = LINE_HYPHEN
        else:
            plain = unicodedata.normalize("NFKD", SAME.get(original, original)).casefold()
            if not original.isdecimal() and any(c.isdecimal() for c in plain):
                plain = original  # x² isn't x2, and ½ doesn't contain a 1
        for c in plain:
            if c.isspace():
                space = True
                continue
            if space and chars and _in_word(c):
                before = chars[-1]
                if _in_word(before) or (
                    c.isdigit() and before in ".," and chars[-2:-1] and chars[-2].isdigit()
                ):
                    chars.append(" ")
                    at.append(position - 1)
                    lines.append(line)
            space = False
            chars.append(SAME.get(c, c) if c != LINE_HYPHEN else c)
            at.append(position)
            lines.append(line)
    return "".join(chars), at, lines


_plain_cached = lru_cache(maxsize=16)(_plain)  # an answer quotes the same few passages repeatedly


def _cuts(body: str, at: list[int], i: int) -> bool:
    """Whether a word, a number or one original character continues across this place."""
    if not 0 < i < len(body):
        return False
    before, after = body[i - 1], body[i]
    if at[i - 1] == at[i] or LINE_HYPHEN in (before, after):
        return True
    if _in_word(before) and _in_word(after):
        return True
    if after in ".,":
        return before.isdigit() and body[i + 1 : i + 2].isdigit()
    return before in ".," and after.isdigit() and body[max(i - 2, 0) : i - 1].isdigit()


def _pattern(piece: str) -> re.Pattern:
    """Finds a plain piece, with or without the hyphen where a line breaks a word."""
    parts = []
    for i, c in enumerate(piece):
        if c in ("-", LINE_HYPHEN):
            parts.append(f"[-{LINE_HYPHEN}]")
        else:
            if i and c.isalpha() and piece[i - 1].isalpha():
                parts.append(f"{LINE_HYPHEN}?")
            parts.append(re.escape(c))
    return re.compile("".join(parts))


def split_quote(quote: str) -> list[str]:
    pieces = re.split(r"\[?(?:\.{3,}|…)\]?", quote)
    return [piece.strip() for piece in pieces if piece.strip()]


def locate(
    pieces: list[str], text: str, max_skipped_lines: int | None = 1
) -> list[tuple[int, int]] | None:
    """Where the pieces stand in the text, in order, or None if one is missing."""
    if len(pieces) > MAX_PIECES or sum(map(len, pieces)) > MAX_QUOTE:
        return None
    spans = _locate(pieces, text, max_skipped_lines)
    if spans is None and pieces and pieces[-1].endswith((".", ",")):
        # the answer's own punctuation often ends up inside the quote
        spans = _locate([*pieces[:-1], pieces[-1].rstrip(".,")], text, max_skipped_lines)
    return spans


def _locate(
    pieces: list[str], text: str, max_skipped_lines: int | None
) -> list[tuple[int, int]] | None:
    wanted = [_plain(piece)[0] for piece in pieces]
    if not all(wanted) or not any(c.isalnum() for piece in wanted for c in piece):
        return None
    body, at, lines = _plain_cached(text)

    # From the last piece to the first, the places from which the rest of the quote can be found.
    # Trying every combination instead would take forever on a row of "$ ... $ ... $".
    following, found = None, []
    for piece in reversed(wanted):
        places = []
        pattern = _pattern(piece)
        match = pattern.search(body)
        while match:
            start, end = match.span()
            if not _cuts(body, at, start) and not _cuts(body, at, end):
                span = (at[start], at[end - 1] + 1)
                if following is None:
                    places.append((start, span, None, end, end))
                else:
                    i = bisect_left(following, end, key=lambda place: place[0])
                    if i == len(following):
                        break
                    skipped = lines[following[i][0]] - lines[end - 1] - 1
                    if max_skipped_lines is None or skipped <= max_skipped_lines:
                        # the earliest place that follows also leads to the earliest end
                        places.append((start, span, following[i], following[i][3], end))
            match = pattern.search(body, start + 1)
        if not places:
            return None
        following = places
        found.insert(0, places)

    # The pieces that stand closest together: in a table, the label of the figure's own row
    chain = [min(following, key=lambda place: place[3] - place[0])]
    while chain[-1][2]:
        chain.append(chain[-1][2])
    _move_later(chain, found, lines, max_skipped_lines)
    return [place[1] for place in chain]


def _move_later(chain, found, lines, max_skipped_lines) -> None:
    """Move each piece between the first and the last as near to the one after it as it can be."""
    # first the places that can be reached from the first piece, so that none moves out of reach
    reachable = [chain[:1]]
    for k in range(1, len(chain) - 1):
        before, places, i = reachable[-1], [], 0
        for place in found[k]:
            while i < len(before) and before[i][4] <= place[0]:
                i += 1
            if i and (
                max_skipped_lines is None
                or lines[place[0]] - lines[before[i - 1][4] - 1] - 1 <= max_skipped_lines
            ):
                places.append(place)
        reachable.append(places)
    for k in range(len(chain) - 2, 0, -1):
        i = bisect_right(reachable[k], chain[k + 1][0], key=lambda place: place[4])
        chain[k] = reachable[k][i - 1]


DIGITS = r"(?>[0-9]{1,3}(?:,[0-9]{2,3})*,[0-9]{3}(?![0-9])|[0-9]+)(?:\.[0-9]++)?+"
NUMBER = re.compile(
    r"(?P<name>[^\W\d_][-\u2010\u2011]?)?(?P<currency>[$€£₹]\s*+)?(?<![0-9])(?<![0-9]\.)"
    rf"(?P<digits>{DIGITS})"
    r"(?=(?P<gap>\s*+)(?P<unit>%|[^\W\d_]++)?(?P<code>[-\u2010\u2011][A-Z])?)"
)
YEAR = re.compile(r"(?:19|20)[0-9]{2}")
SCALES = {"thousand": 3, "lakh": 5, "million": 6, "crore": 7, "billion": 9, "trillion": 12}
# only after a currency sign or right after the number
SHORT_SCALES = {"k": 3, "m": 6, "mm": 6, "mn": 6, "b": 9, "bn": 9, "t": 12}
PERCENT = {"%", "percent", "percentage", "point", "points"}
OTHER_UNITS = {"x", "bp", "bps"}
SHARES_UNIT = re.compile(rf"[\s,]*(?:,|to|and|[{DASHES}-])\s*")
NOT_PERCENT = re.compile(rf"\s*,|\s+[{DASHES}-]")
MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
MONTH_END = r"(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?\b"
DATE = re.compile(
    rf"\b(?P<month>{MONTHS}){MONTH_END}\.?\s*+(?P<day>[0-9]{{1,2}})(?![0-9])"
    rf"|(?<![0-9])(?P<day_first>[0-9]{{1,2}})\s++(?P<month_last>{MONTHS}){MONTH_END}"
)


@dataclass(frozen=True)
class Number:
    text: str
    value: Decimal
    currency: bool
    scale: int | None  # the power of ten of the word after it
    percent: bool
    start: int  # of the digits
    span: tuple[int, int]  # with currency sign and unit


@dataclass(frozen=True)
class Source:
    value: Decimal
    scale: int | None = None
    any_unit: bool = False  # may be in thousands, millions or billions without saying so
    is_sum: bool = False
    percent_shift: int = 0  # 2 for a ratio, which is a percentage only after times 100


def _read_numbers(text: str) -> Iterator[Number]:
    for m in NUMBER.finditer(text):
        digits, word = m["digits"], m["unit"] or ""
        unit, attached = word.casefold(), word and not m["gap"]
        scale = SCALES.get(unit)
        if scale is None and (m["currency"] or attached):
            scale = SHORT_SCALES.get(unit)
        percent = unit in PERCENT
        has_unit = scale is not None or percent
        # 3M, Q4, 10-K and 10b-5 are names, but not FY2018, 99.9M or $3M
        if digits.isdigit() and not m["currency"] and not YEAR.fullmatch(digits):
            if m["name"] or (m["code"] and not word and not m["gap"]):
                continue
            if attached and (unit in ("k", "m", "b", "t") or not (has_unit or unit in OTHER_UNITS)):
                continue
        yield Number(
            digits,
            Decimal(digits.replace(",", "")),
            bool(m["currency"]),
            scale,
            percent,
            m.start("digits"),
            (
                m.start("currency" if m["currency"] else "digits"),
                m.end("unit" if has_unit else "digits"),
            ),
        )


def _numbers(text: str) -> list[Number]:
    """The numbers, where "$1.7 to $1.9 billion" gives both the unit."""
    numbers = list(_read_numbers(text))
    for i in range(len(numbers) - 2, -1, -1):
        this, following = numbers[i], numbers[i + 1]
        if (
            this.scale is None
            and not this.percent
            and not YEAR.fullmatch(this.text)
            and (this.currency or not following.currency)
            and SHARES_UNIT.fullmatch(text, this.span[1], following.span[0])
        ):
            # "22 to 23%", but not "0.048, 4.8%" or the cells of "503 - 4.8%"
            apart = NOT_PERCENT.match(text, this.span[1])
            percent = following.percent and not this.currency and not apart
            numbers[i] = replace(this, scale=following.scale, percent=percent)
    return numbers


def _dates(text: str) -> Iterator[tuple[int, tuple[str, int]]]:
    """Each day of a month: its position, month and day."""
    for m in DATE.finditer(text):
        group = "day" if m["day"] else "day_first"
        yield m.start(group), (m["month"] or m["month_last"], int(m[group]))


def _supports(source: Source, number: Number) -> bool:
    """Whether the number is the source's, rounded to the decimals it is written with."""
    decimals = len(number.text.partition(".")[2])
    if number.scale is None:
        if not (decimals or number.percent or source.is_sum):
            return source.value == number.value  # "9 cases" isn't the 8.89 of another quote
        shifts = [source.percent_shift if number.percent else 0]
    elif source.scale is not None:
        shifts = [source.scale - number.scale]
    elif source.any_unit:
        shifts = [0, *(unit - number.scale for unit in (0, 3, 6, 9))]
    else:
        return False
    half = Decimal(5).scaleb(-decimals - 1)
    return any(
        abs((source.value.scaleb(shift) if shift else source.value) - number.value) <= half
        for shift in shifts
    )


OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
CONSTANTS = {Decimal(n) for n in (1, 2, 100, 365)}  # for percentages, averages and days


def _calculate(expression: str, quoted: dict[Decimal, set[int | None]]) -> Source | None:
    """The result of a sum of at least two quoted numbers, or None. `quoted` has the scales
    each number is quoted with."""
    if len(expression) > MAX_SUM:
        return None
    plain = "".join(SAME.get(c, c) for c in expression).replace("×", "*").replace("÷", "/")
    plain, equals, stated = plain.partition("=")

    numbers = list(_read_numbers(plain))
    terms = [n for n in numbers if n.scale is not None or n.value not in CONSTANTS]
    units = {n.scale for n in terms} or {None}
    if len(units) != 1 or sum(n.value in quoted for n in numbers) < 2:
        return None
    (unit,) = units
    quoted_units = set()
    for n in terms:
        scales = quoted.get(n.value, set())
        if not (scales if unit is None else scales & {None, unit}):
            return None
        quoted_units |= scales
    if unit is None and len(quoted_units) == 1:
        (unit,) = quoted_units

    # each number becomes its index, so that Python's parser can read the sum
    for i, n in reversed(list(enumerate(numbers))):
        plain = f"{plain[: n.span[0]]} {i} {plain[n.span[1] :]}"
    plain = " ".join(plain.split())
    if re.search(r"[^0-9 +*/()-]", plain):
        return None
    values = [n.value / 100 if n.percent else n.value for n in numbers]

    def result(node: ast.expr) -> Decimal:
        match node:
            case ast.Constant(value=i):
                return values[i]
            case ast.UnaryOp(op=ast.USub(), operand=operand):
                return -result(operand)
            case ast.BinOp(left=left, op=op, right=right) if type(op) in OPERATORS:
                return OPERATORS[type(op)](result(left), result(right))
        raise SyntaxError

    try:
        tree = ast.parse(plain, mode="eval").body
        value = abs(result(tree))
    except (SyntaxError, ArithmeticError):
        return None

    in_percent = 100 in values
    is_ratio = any(n.percent for n in numbers) or any(
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and not (isinstance(node.right, ast.Constant) and values[node.right.value] in CONSTANTS)
        for node in ast.walk(tree)
    )
    source = Source(
        value,
        scale=None if in_percent or is_ratio else unit,
        any_unit=not in_percent and unit is None,
        is_sum=True,
        percent_shift=2 if is_ratio and not in_percent else 0,
    )
    if equals:
        results = list(_read_numbers(stated))
        if len(results) != 1 or not _supports(source, results[0]):
            return None
        start, end = results[0].span
        if stated[:start].strip() or not re.fullmatch(r"\s*[^\W\d_]*\s*", stated[end:]):
            return None  # only a word such as "days" may follow
    return source


CITATION = re.compile(r"\[\s*+([0-9]++)\s*+[,:]?\s*+[\"“”„](.*)", re.DOTALL)
SUM = re.compile(r"\[\s*+=")
QUOTATION_IN_BRACKETS = re.compile(r"\[[^\[\]]*[\"“”„][^\[\]]*[\"“”]\s*+\]$")
NEXT_MARKER = re.compile(rf"{CITATION.pattern}|{SUM.pattern}", re.DOTALL)
UNDECIDED = re.compile(rf"\[[\s0-9.,:+*/×÷()$€£₹%={DASHES}-]*+\]?")
OPERATOR = re.compile(rf"[+*/×÷{DASHES}-]")

SENTENCE_END = re.compile(r"[.!?][\"'”’)\]*_]*$")
# ponytail: "He joined Acme Inc. The company grew" stays one sentence, which only makes the
# "no source" mark miss the first half. Look at the next word if that matters.
ABBREVIATION = re.compile(
    r"(?:^|[\s(])(?:Inc|Corp|Co|Ltd|Mr|Mrs|Ms|Dr|Prof|St|Jr|Sr|Rs|Ph\.D"
    r"|(?i:vs|approx|cf|al|incl|excl)|[A-Za-z](?:\.[A-Za-z])*)\.$"
)
# these may also end a sentence, which a capital letter then shows
BEFORE_DIGIT_OR_LOWER = re.compile(
    rf"(?:^|[\s(])(?:Figs?|Sept|{MONTHS}|(?i:nos?|etc|est|dept|plc))\.$"
)
LIST_NUMBER = re.compile(r"^\s*[0-9]{1,2}[.)]\s")
PASSAGE_NUMBERS = re.compile(rf"\[\s*+[0-9]{{1,2}}(?:[\s,{DASHES}-]++[0-9]{{1,2}})*+\s*+\]")
YES_OR_NO = re.compile(r"\W*(?:yes|no)\W*", re.IGNORECASE)
DECLINED = re.compile(
    r"\W*the documents do(?:n't| not) say\b"
    r"(?:(?!\b(?:but|however|although|though|yet|still)\b)[^,;:])*",
    re.IGNORECASE,
)


class Checker:
    """Turns the text of an answer, as it arrives, into events for the screen."""

    def __init__(self, question: str, hits: list[Hit]):
        self.hits = hits
        context = [question]
        for hit in hits:
            # Only the title and the heading count. A heading has no digits, so the last match is
            # the page number, whatever the title contains.
            title, _, heading = hit.header.rpartition(f" | page {hit.page}")
            context += [title, heading]
        self.sources = {
            Source(number.value, number.scale) for text in context for number in _numbers(text)
        }
        self.dates = {
            date for text in [*context, *(hit.text for hit in hits)] for _, date in _dates(text)
        }
        self.quoted: dict[Decimal, set[int | None]] = {}
        self.cited_passages: set[int] = set()
        self.citation_numbers: dict[tuple, int] = {}
        self.events: list[dict] = []
        self.marker = ""  # from an open bracket on, until it is clear what it is
        self.possible_end = 0  # of a marker that a quotation in brackets may have ended
        self.skipping = False  # the rest of a marker that got too long
        self.space = ""  # whitespace waits, because the space before a marker isn't shown
        self.sentences = self.declined = 0
        self._start_sentence()

    def feed(self, text: str) -> list[dict]:
        self.events = []
        for c in text:
            self._take(c)
        return self.events

    def finish(self) -> list[dict]:
        self.events = []
        while self.possible_end:
            self._end_marker_early()
        self._end_sentence()
        declined = 0 < self.sentences == self.declined
        self.events.append({"type": "done", "declined": declined})
        return self.events

    def _start_sentence(self) -> None:
        self.sentence = ""
        self.space_before_marker = ""
        self.sentence_over = False  # its full stop stands before a bracket
        self.has_source = False
        self.open_sums: list[str] = []
        self.sums_tried = 0

    def _take(self, c: str) -> None:
        if self.skipping:
            self.skipping = c not in "]\n"
            if c != "\n":
                return
        if self.marker:
            self.marker += c
            self._read_marker()
        elif c == "[":
            self.marker = c
        elif c.isspace():
            self.space += c
        else:
            self._show(c)

    def _read_marker(self) -> None:
        marker, closed = self.marker, self.marker[-1] == "]"
        if citation := CITATION.match(marker):
            # A "]" inside the quote doesn't end the marker. Something after the quote is ignored.
            rest = citation[2][:-1]
            all_closed = len(re.findall('["“”]', rest)) % 2 == 1
            complete = closed and (
                rest.rstrip().endswith(('"', "”", "“"))
                or (all_closed and marker.count("[") == marker.count("]"))
            )
            if complete and not all_closed and QUOTATION_IN_BRACKETS.search(citation[2]):
                # [1 "The label [“net”] may go on, or the model forgot the end
                self.possible_end = self.possible_end or len(marker)
                complete = False
            if self.possible_end and (
                len(marker) > MAX_MARKER or NEXT_MARKER.search(marker, self.possible_end)
            ):
                self._end_marker_early()
                return
        elif SUM.match(marker):
            complete = closed
        elif UNDECIDED.fullmatch(marker) and (not closed or self._check_sum(marker[1:-1].strip())):
            complete = closed
        elif PASSAGE_NUMBERS.fullmatch(marker) or (
            closed and UNDECIDED.fullmatch(marker) and OPERATOR.search(marker)
        ):
            # Perhaps a sum before its quotes. Nobody knows yet, so it is shown, but may still
            # count. After a full stop it belongs to the sentence before it, as a marker does.
            self.marker = ""
            self.open_sums.append(marker[1:-1].strip())
            over = self._starts_sentence("[")
            self._add(marker)
            self.sentence_over = over
            return
        else:
            self.marker = ""
            self._show("[")
            for c in marker[1:]:
                self._take(c)
            return

        if complete or len(marker) > MAX_MARKER:
            self.marker, self.possible_end = "", 0
            self.space_before_marker += self.space or " "
            self.space = ""
            if len(marker) > MAX_MARKER:
                self.skipping = not closed
            elif citation:
                self._cite(citation)
            elif SUM.match(marker):
                expression = marker[1:-1].strip().removeprefix("=").strip()
                if not self._check_sum(expression):
                    self.open_sums.append(expression)  # its quotes may still follow

    def _end_marker_early(self) -> None:
        marker, end = self.marker, self.possible_end
        self.marker, self.possible_end = "", 0
        self.space_before_marker += self.space or " "
        self.space = ""
        self._cite(CITATION.match(marker[:end]))
        for c in marker[end:]:
            self._take(c)

    def _end_marker_early(self) -> None:
        marker, end = self.marker, self.possible_end
        self.marker, self.possible_end = "", 0
        self.space_before_marker += self.space or " "
        self.space = ""
        self._cite(CITATION.match(marker[:end]))
        for c in marker[end:]:
            self._take(c)

    def _cite(self, citation: re.Match) -> None:
        passage = int(citation[1])
        pieces = split_quote(re.split('["“”][^"“”]*$', citation[2])[0])
        hit = self.hits[passage - 1] if 0 < passage <= len(self.hits) else None
        found = hit is not None and locate(pieces, hit.text) is not None
        if found:
            numbers = [number for piece in pieces for number in _numbers(piece)]
            self._quote(numbers)
            self.sources.update(
                Source(n.value, n.scale, any_unit=not (n.percent or YEAR.fullmatch(n.text)))
                for n in numbers
            )
            # a table's years stand in its header, not in the quote
            if passage not in self.cited_passages:
                self.cited_passages.add(passage)
                years = [n for n in _numbers(hit.text) if YEAR.fullmatch(n.text)]
                self.sources.update(Source(n.value) for n in years)
        key = (passage, *(_plain(piece)[0] for piece in pieces))
        self.has_source = True
        self.events.append(
            {
                "type": "citation",
                "number": self.citation_numbers.setdefault(key, len(self.citation_numbers) + 1),
                "document_id": str(hit.document_id) if hit else None,
                "filename": hit.filename if hit else None,
                "page": hit.page if hit else None,
                "pieces": pieces,
                "found": found,
            }
        )

    def _quote(self, numbers: list[Number]) -> None:
        for number in numbers:
            self.quoted.setdefault(number.value, set()).add(number.scale)

    def _check_sum(self, expression: str) -> bool:
        """Accept a sum of quoted numbers if the sentence states its result."""
        if self.sums_tried == MAX_SUMS:
            return False
        source = _calculate(expression, self.quoted)
        if source is None:
            return False
        self.sums_tried += 1
        results = [n for n in self._stated() if _supports(source, n)]
        if not results:
            return False
        self.sources.add(source)
        self._quote(results)  # another sum may use them
        self.has_source = True
        self.events.append({"type": "sum", "expression": expression})
        return True

    def _stated(self) -> list[Number]:
        """The numbers of the sentence so far that need a source."""
        text = PASSAGE_NUMBERS.sub(" ", LIST_NUMBER.sub(" ", self.sentence))
        days = {position for position, date in _dates(text) if date in self.dates}
        return [number for number in _numbers(text) if number.start not in days]

    def _show(self, c: str) -> None:
        if self._starts_sentence(c):
            self._end_sentence()
        self._add(c)

    def _add(self, text: str) -> None:
        text = self.space + text
        self.space = self.space_before_marker = ""
        self.sentence_over = False
        self.sentence += text
        if self.events and self.events[-1]["type"] == "token":
            self.events[-1]["text"] += text
        else:
            self.events.append({"type": "token", "text": text})

    def _starts_sentence(self, c: str) -> bool:
        if not self.sentence:
            return False
        if "\n" in self.space or (self.sentence_over and c not in ".,;:!?)%"):
            return True
        if not (self.space or self.space_before_marker) or c in ".,;:!?)%":
            return False
        if "\n" in self.space_before_marker and not c.islower():
            return True
        end = self.sentence[-20:]
        return bool(
            SENTENCE_END.search(end)
            and not ABBREVIATION.search(end)
            and not ((c.isdigit() or c.islower()) and BEFORE_DIGIT_OR_LOWER.search(end))
            and not LIST_NUMBER.fullmatch(self.sentence + " ")
        )

    def _end_sentence(self) -> None:
        if not self.sentence and not self.has_source:
            return
        for expression in self.open_sums:
            self._check_sum(expression)
        unsupported = [
            number.text
            for number in self._stated()
            if not any(_supports(source, number) for source in self.sources)
        ]
        declined = DECLINED.fullmatch("".join(SAME.get(c, c) for c in self.sentence)) is not None
        claims = any(c.isalnum() for c in self.sentence) and not YES_OR_NO.fullmatch(self.sentence)
        self.events.append(
            {
                "type": "sentence",
                "no_source": claims and not self.has_source and not declined,
                "numbers": list(dict.fromkeys(unsupported)),
            }
        )
        self.sentences += 1
        self.declined += declined
        self._start_sentence()
