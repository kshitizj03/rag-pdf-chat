"""Split one page into passages that fit the embedding model. A passage never crosses a page."""

import math
import re
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import Path

from tokenizers import Tokenizer

_TOKENIZER = Tokenizer.from_file(str(Path(__file__).parent / "data" / "bge-small-tokenizer.json"))
# the model takes 512: 2 special tokens, 400 of text, the rest for the header
HEADER_TOKENS = 110


@dataclass(frozen=True)
class Passage:
    page: int
    position: int
    header: str
    text: str


def count_tokens(text: str) -> int:
    """Tokens, or a twelfth of the characters if that is more: an unknown word is one token however
    long it is, and the checker's work grows with the characters. The example reports are split the
    same without this. Blanks don't count, as the gaps between a table's columns are full of them.
    """
    tokens = len(_TOKENIZER.encode(text, add_special_tokens=False).ids)
    return max(tokens, math.ceil(len("".join(text.split())) / 12))


def _cut(text: str, max_tokens: int) -> list[str]:
    """Halve until every piece fits."""
    if len(text) <= 1 or count_tokens(text) <= max_tokens:
        return [text]
    middle = len(text) // 2
    return _cut(text[:middle], max_tokens) + _cut(text[middle:], max_tokens)


def _is_heading(line: str) -> bool:
    return (
        len(line) <= 80
        and any(c.isalpha() for c in line)
        and not any(c.isdigit() for c in line)
        and not line.endswith((".", ",", ";"))
        and line.lower() != "table of contents"  # a link printed at the top of most filing pages
    )


def split_page(text: str, page: int, filename: str, max_tokens: int = 400) -> list[Passage]:
    # Blanks count nothing, so gaps get an end. The widest in the example reports has 240.
    lines = [re.sub(r"(\s{250})\s+", r"\1", line.strip()) for line in text.splitlines()]
    # the tokenizer counts any unbroken word over 100 characters as one unknown token, so cut those
    lines = [re.sub(r"\S{100}(?=\S)", r"\g<0> ", line) for line in lines]

    # A unit is (line number, text, tokens): a whole line, or a word of a line too long to keep.
    # The tokenizer splits on whitespace first, so joined units never count more than their sum.
    units = []
    for number, line in enumerate(lines):
        tokens = count_tokens(line)
        if tokens <= max_tokens:
            units.append((number, line, tokens))
        else:
            for word in line.split(" "):
                units += [(number, part, count_tokens(part)) for part in _cut(word, max_tokens)]

    chunks, current, total = [], [], 0
    for unit in units:
        if total + unit[2] > max_tokens:
            # end at a blank line if one lies in the last quarter
            end, before = len(current), 0
            for i, (number, _, tokens) in enumerate(current):
                if not lines[number] and before >= 0.75 * total:
                    end = i
                before += tokens
            chunks.append(current[:end])
            current = current[end:]
            total = sum(tokens for _, _, tokens in current)
            if total + unit[2] > max_tokens:
                chunks.append(current)
                current, total = [], 0
        current.append(unit)
        total += unit[2]
    chunks.append(current)

    title = re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE)[:60]
    headings, latest = [], None  # for each line, the nearest heading at or above it
    for line in lines:
        if _is_heading(line):
            latest = line
        headings.append(latest)

    passages = []
    for chunk in chunks:
        body = "\n".join(
            " ".join(part for _, part, _ in group) for _, group in groupby(chunk, itemgetter(0))
        ).strip()
        if not body:
            continue
        first = next(number for number, part, _ in chunk if part)
        heading = headings[first]
        header = f"{title} | page {page}" + (f" | {heading}" if heading else "")
        header = _cut(header, HEADER_TOKENS)[0]  # only odd scripts or punctuation runs are cut
        passages.append(Passage(page, len(passages), header, body))
    return passages
