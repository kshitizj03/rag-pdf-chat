import random
import re

import pytest


def words(n, seed=0):
    rng = random.Random(seed)
    vocabulary = ["revenue", "liquidity", "the", "8,709", "(1.2%)", "non-GAAP", "$", "EBITDA", "–"]
    return " ".join(rng.choice(vocabulary) for _ in range(n))


LONG_PAGE = "\n".join(
    ["Liquidity and Capital Resources"]
    + [words(20, i) if i % 9 else "" for i in range(200)]
    + ["." * 3000, "x" * 3000 + " " + "资" * 900, words(800)]
)


def split(text, filename="3M 2018 10-K.pdf"):
    from app.passages import split_page

    return split_page(text, 4, filename)


def test_every_passage_fits():
    from app.passages import count_tokens

    filename = "资" * 80 + ".pdf"
    heading = "A " + "." * 70 + "x"
    passages = split(heading + "\n" + LONG_PAGE, filename)
    assert len(passages) > 5
    for passage in passages:
        assert count_tokens(passage.text) <= 400
        assert count_tokens(passage.header + "\n" + passage.text) + 2 <= 512
    assert [(p.page, p.position) for p in passages] == [(4, i) for i in range(len(passages))]


def test_long_text_is_counted_in_full():
    from app.passages import count_tokens

    assert count_tokens("the " * 2000) == 2000


def test_no_text_is_lost():
    joined = "".join(p.text for p in split(LONG_PAGE))
    assert "".join(joined.split()) == "".join(LONG_PAGE.split())


def test_lines_are_kept_whole():
    lines = [words(20, i) for i in range(100)]
    passages = split("\n".join(lines))
    assert [line for p in passages for line in p.text.split("\n")] == lines


def test_passage_ends_at_a_late_blank_line():
    before = [("the " * 50).strip()] * 7  # 350 tokens, so the blank line is in the last quarter
    passages = split("\n".join(before + ["", "the " * 40, "the " * 40]))
    assert passages[0].text == "\n".join(before).strip()


def test_early_blank_line_is_ignored():
    text = "\n".join(["the " * 50] * 2 + [""] + ["the " * 50] * 10)
    assert len(split(text)[0].text.split()) == 400


def test_one_enormous_line_is_cut():
    from app.passages import count_tokens

    line = " ".join(f"w{i}" for i in range(5000))
    passages = split(line)
    assert all(count_tokens(p.text) <= 400 for p in passages)
    assert " ".join(p.text for p in passages) == line  # cut at spaces, not inside words


@pytest.mark.parametrize("text", [" \n ", "", "\n\n"])
def test_blank_page_gives_nothing(text):
    assert split(text) == []


def test_header():
    [passage] = split("Item 7\nLiquidity and Capital Resources\nCash was 5 billion.")
    assert passage.header == "3M 2018 10-K | page 4"  # nothing qualifies at or above line one
    [passage] = split("Liquidity and Capital Resources\nCash was 5 billion.")
    assert passage.header == "3M 2018 10-K | page 4 | Liquidity and Capital Resources"


def test_header_uses_the_closest_heading_above():
    body = [words(20, i) + " 1." for i in range(60)]
    text = "\n".join(["First Heading", *body[:10], "Second Heading", "ends with a comma,", *body])
    headers = [p.header for p in split(text, "A.PDF")]
    assert headers[0] == "A | page 4 | First Heading"
    assert headers[-1] == "A | page 4 | Second Heading"


def test_long_filename_is_cut():
    [passage] = split("5", "a" * 100 + ".pdf")
    assert passage.header == "a" * 60 + " | page 4"


def test_same_input_same_output():
    assert split(LONG_PAGE) == split(LONG_PAGE)


def test_unbroken_text_is_cut():
    from app.passages import count_tokens

    line = "abcdefghij" * 10_000  # the tokenizer would call this a single unknown token
    passages = split(line)
    words = [word for p in passages for word in p.text.split()]
    assert max(map(len, words)) == 100
    assert "".join(words) == line
    assert len(passages) > 1
    assert all(count_tokens(p.text) <= 400 for p in passages)
    [passage] = split("a" * 100)
    assert passage.text == "a" * 100


def test_long_unknown_words_dont_make_a_long_passage():
    # one token each for the tokenizer, but the checker's work grows with the characters
    passages = split("\n".join([" ".join(["1○" * 50] * 10)] * 29))
    assert max(len(p.text) for p in passages) <= 5000


def test_a_line_with_one_ordinary_word_counts_once():
    [passage] = split("\n".join(["Management"] * 400))
    assert passage.text.count("Management") == 400


def test_a_very_wide_gap_is_shortened():
    [passage] = split("1" + " " * 3000 + "2" + " " * 250 + "3")
    assert passage.text == "1" + " " * 250 + "2" + " " * 250 + "3"


def test_the_gaps_of_a_table_dont_make_its_passages_shorter():
    rows = [("Net sales", "32,765", "31,657"), ("Cost of sales", "16,682", "16,055")] * 60
    narrow, wide = (split("\n".join(gap.join(row) for row in rows)) for gap in (" ", " " * 200))
    assert len(narrow) > 1
    assert [p.text for p in narrow] == [re.sub(" +", " ", p.text) for p in wide]


@pytest.mark.parametrize("link", ["Table of Contents", "TABLE OF CONTENTS"])
def test_table_of_contents_link_is_not_a_heading(link):
    [passage] = split(f"{link}\nCash was 5 billion.")
    assert passage.header == "3M 2018 10-K | page 4"
    text = "\n".join(["Liquidity", link, *[words(20, i) + " 1." for i in range(60)]])
    assert split(text)[-1].header == "3M 2018 10-K | page 4 | Liquidity"


def test_long_page_without_a_heading_is_scanned_once(monkeypatch):
    from app import passages

    scanned = []
    monkeypatch.setattr(passages, "_is_heading", lambda line: scanned.append(line))
    lines = [words(20, i) for i in range(500)]

    assert len(split("\n".join(lines))) > 20
    assert len(scanned) <= len(lines)
