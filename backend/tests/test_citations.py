import random
import re
import time
from uuid import UUID

import pytest

ROW = "Total Company 93,516 91,536 $1,577"


@pytest.mark.parametrize(
    "pieces, text, expected",
    [
        (["Total Company", "$ 1,577"], ROW, ["Total Company", "$1,577"]),
        (["1,577"], "11,577", None),
        (["1,577"], "1,577.5", None),
        (["1,577"], "1,577,000", None),
        (["577"], "1,577", None),
        (["(1,577)"], "(1,577) (1,373)", ["(1,577)"]),
        (["include"], "including", None),
        (
            ['the company\'s "own" plan'],
            "In the Company’s “own”\u00a0\nplan.",
            ["the Company’s “own”\u00a0\nplan"],
        ),
        (["Net sales", "32,765"], "Net sales\n(Millions)\n32,765", ["Net sales", "32,765"]),
        (["Net sales", "32,765"], "Net sales\n(Millions)\n2018\n32,765", None),
        (["32,765", "Net sales"], "Net sales 32,765", None),
        ([], ROW, None),
        (["\u200b"], ROW, None),
        (["512"], "5 12", None),
        (["5 12"], "512", None),
        (["5 12"], "5\n12", ["5\n12"]),
        (["5 rose"], "5rose", None),
        (["Total", "93,516."], ROW, ["Total", "93,516"]),
        (["Total,", "93,516"], ROW, None),
        (["1,577."], "1,577 and 1,577.", ["1,577."]),
        (["1,"], "1,577", None),
        (["$"], ROW, None),
        # word boundaries
        (["We are nowhere"], "We are now here.", None),
        (["is notable to pay"], "The company is not able to pay.", None),
        (["There is notable"], "There is no table.", None),
        (["The amount was 1,234"], "The amount was 1, 234.", None),
        (["1, 234"], "The amount was 1,234.", None),
        (["We are  now here"], "We are now\nhere.", ["We are now\nhere"]),
        (["$ 32,765 ( net )"], "$32,765 (net)", ["$32,765 (net)"]),
        # inside one character
        (["The dividend was 1"], "The dividend was ½ per share", None),
        (["2 per share"], "The dividend was ½ per share", None),
        (["was ½ per"], "The dividend was ½ per share", ["was ½ per"]),
        (["1/2"], "½", None),
        (["x2"], "x²", None),
        (["CO2"], "CO₂", None),
        (["10 m2"], "10 ㎡", None),
        (["a"], "㏂", None),
        (["final offices"], "The ﬁnal oﬃces", ["ﬁnal oﬃces"]),
        (["f"], "ﬁ", None),
        # a word broken at the end of a line
        (
            ["The cooperation agreement"],
            "The co-\noperation agreement",
            ["The co-\noperation agreement"],
        ),
        (
            ["The co-operation agreement"],
            "The co-\noperation agreement",
            ["The co-\noperation agreement"],
        ),
        (
            ["The co-\noperation agreement"],
            "The co-\noperation agreement",
            ["The co-\noperation agreement"],
        ),
        (
            ["long-term cooperation"],
            "a long-\nterm co- \n operation",
            ["long-\nterm co- \n operation"],
        ),
        (["The cooperation"], "The co\u00ad\noperation", ["The co\u00ad\noperation"]),
        (["cooperation"], "co-operation", None),
        (["1020"], "10-\n20", None),
        (["able to pay"], "It is un-\nable to pay", None),
        (["It is un"], "It is un-\nable to pay", None),
        # accents
        (["Caf\u00e9"], "The Cafe\u0301 rose", ["Cafe\u0301"]),
        (["Cafe\u0301"], "The Caf\u00e9 rose", ["Caf\u00e9"]),
        (["Cafe"], "The Caf\u00e9 rose", None),
        (["Cafe"], "The Cafe\u0301 rose", None),
        (["L'opération est"], "L'opé-\nration est", ["L'opé-\nration est"]),
        (["L'opération est"], "L'ope\u0301-\nration est", ["L'ope\u0301-\nration est"]),
        # marks that aren't part of a word
        (["Scotch"], "Scotch™ brand", ["Scotch"]),
        (["Scotch brand"], "Scotch™ brand", ["Scotch™ brand"]),
        (["Scotch brand"], "Scotch® brand", ["Scotch® brand"]),
        (["Scotch™ brand"], "Scotch brand", ["Scotch brand"]),
        # negations
        (["The company can"], "The company can't pay", None),
        (["The company can"], "The company can’t pay", None),
        (["The company can't"], "The company can’t pay", ["The company can’t"]),
        (["compliant"], "The firm was non-compliant", None),
        (["compliant"], "Non-compliant", None),
        (["compliant"], "Anon-compliant", ["compliant"]),
        (
            ["The firm was non-compliant"],
            "The firm was non-compliant",
            ["The firm was non-compliant"],
        ),
        (["3M"], "3M's net sales", ["3M"]),
        (["3M"], "3M’s net sales", ["3M"]),
        (["opération"], "l'opération", ["opération"]),
        (["the"], "the 'test' passed", ["the"]),
    ],
)
def test_locate(pieces, text, expected):
    from app.citations import locate

    spans = locate(pieces, text)
    assert (spans and [text[a:b] for a, b in spans]) == expected


def test_locate_tries_later_occurrences():
    from app.citations import locate

    text = "Total assets\n1\n2\n3\nTotal 7"
    assert locate(["Total", "7"], text) == [(19, 24), (25, 26)]


def test_cells_of_a_table_are_not_joined():
    from app.citations import locate

    # 3M's 2018 report, page 126: the 503 belongs to the second table
    text = """Net Sales                                         Operating Income
Consumer                                                     4,796              4,731
Corporate and Unallocated                                     50                3                6
Elimination of Dual Credit                                         (2,668)             (2,532)

Depreciation & Amortization             Capital Expenditures
Consumer                                               2,757         2,706         115        109
Corporate and Unallocated                                5,551         425        503        410"""
    assert locate(["Corporate and Unallocated", "503"], text) == [
        (text.rindex("Corporate"), text.rindex("Corporate") + 25),
        (text.index("503"), text.index("503") + 3),
    ]


def test_a_quote_has_limits():
    from app.citations import locate

    assert locate(["a"] * 10, "a " * 10)
    assert locate(["a"] * 11, "a " * 11) is None
    assert locate(["a" * 600], "a" * 600)
    assert locate(["a" * 601], "a" * 601) is None


def test_split_quote():
    from app.citations import split_quote

    assert split_quote("... Net sales ... $ 1,577 … 3.5 [...] x....") == [
        "Net sales",
        "$ 1,577",
        "3.5",
        "x",
    ]


DOCUMENT = UUID("00000000-0000-0000-0000-000000000001")
PASSAGES = [
    "Net sales $ 32,765 $ 31,657\nOperating income margins were 22.0 percent. Marketing 12",
    "Total Company 93,516 91,536 $1,577 $1,373",
    "Total assets were 8,709 at December 31, 2018. Grants of $5 billion were agreed.",
]
SALES = '[1 "Net sales $ 32,765"]'
CAPEX = '[2 "Total Company ... $ 1,577"]'


def check(answer, question="", split=None, passages=PASSAGES):
    """The events of an answer, neighbouring tokens joined."""
    from app.citations import Checker
    from app.search import Hit

    hits = [
        Hit(DOCUMENT, "3M.pdf", page, f"3M_2018_10K | page {page}", text, page, None, page - 61)
        for page, text in enumerate(passages, 61)
    ]
    checker = Checker(question, hits)
    parts = [answer] if split is None else split(answer)
    events = [event for part in parts for event in checker.feed(part)] + checker.finish()
    joined = []
    for event in events:
        if event["type"] == "token" and joined and joined[-1]["type"] == "token":
            joined[-1]["text"] += event["text"]
        else:
            joined.append(event)
    return joined


def fields(events, type, field):
    return [event[field] for event in events if event["type"] == type]


def flagged(answer, question="", **options):
    return sum(fields(check(answer, question, **options), "sentence", "numbers"), [])


@pytest.mark.parametrize(
    "answer, expression",
    [
        (f"It was 4.8% {SALES} {CAPEX} [= 1,577 / 32,765].", "1,577 / 32,765"),
        (f"It was 4.8% {SALES} {CAPEX} [1,577 / 32,765].", "1,577 / 32,765"),
        (f"It was 4.8 percent. {SALES} {CAPEX} [= 1,577÷32,765]", "1,577÷32,765"),
        (f"It was 4.8% [= 1,577 / 32,765] {SALES} {CAPEX}.", "1,577 / 32,765"),
        (f"Sales {SALES}. Capex {CAPEX}. That is 4.8% [= 1,577 / 32,765].", "1,577 / 32,765"),
        (f"The rest was $31.2 billion {SALES} {CAPEX} [= 32,765 − 1,577].", "32,765 − 1,577"),
        (
            f"It fell by $31,188 {SALES} {CAPEX} [= -(32,765) + 1,577].",
            "-(32,765) + 1,577 = -31,188",
        ),
        (f"It was 4.8% {SALES} {CAPEX} [= $1,577 / $32,765 * 100].", "$1,577 / $32,765 * 100"),
        (f"It was 4.8% {SALES} {CAPEX} [$ 1,577 / $32,765].", "$ 1,577 / $32,765"),
        (
            'It rose 14.9% [2 "Total Company ... $1,577 $1,373"] [= 1,577 / 1,373 - 1].',
            "1,577 / 1,373 - 1",
        ),
        (f"It was 4.8% {SALES} {CAPEX} [= 1,577 / 32,765 = 4.8%].", "1,577 / 32,765 = 4.8%"),
        (f"It was 4.8% {SALES} {CAPEX} [1,577 / 32,765 = 0.048].", "1,577 / 32,765 = 0.048"),
        (f"It was 4.8% {SALES} {CAPEX} [= 1,577 / 32,765 * 100%].", "1,577 / 32,765 * 100%"),
        (
            f"It was 4.8% {SALES} {CAPEX} [= $1,577 million / $32,765 million].",
            "$1,577 million / $32,765 million",
        ),
        (
            f"It was $34.3 billion {SALES} {CAPEX} [= 1,577 million + 32,765 million].",
            "1,577 million + 32,765 million",
        ),
        (f"It takes 17.6 days {SALES} {CAPEX} [= 1,577 / 32,765 * 365].", "1,577 / 32,765 * 365"),
        (
            f"On average $17.2 billion {SALES} {CAPEX} [= (1,577 + 32,765) / 2].",
            "(1,577 + 32,765) / 2",
        ),
        (f"It was 20.8x {SALES} {CAPEX} [= 32,765 / 1,577 = 20.8x].", "32,765 / 1,577 = 20.8x"),
        (
            f"It takes 17.6 days {SALES} {CAPEX} [= 1,577 / 32,765 * 365 = 17.6 days].",
            "1,577 / 32,765 * 365 = 17.6 days",
        ),
        (f"It was 4.8% or 0.048, 4.8% {SALES} {CAPEX} [= 1,577 / 32,765].", "1,577 / 32,765"),
        (f"It was 4.8% [1,577 / 32,765] {SALES} {CAPEX}.", "1,577 / 32,765"),
        (f"It was 20.8x {SALES} {CAPEX} [= 32,765 / 1,577].", "32,765 / 1,577"),
        (f"It was 51,670,405 {SALES} {CAPEX} [= 1,577 × 32,765].", "1,577 × 32,765"),
    ],
)
def test_checked_sum(answer, expression):
    events = check(answer)
    assert fields(events, "sum", "expression") == [expression]
    assert fields(events, "sentence", "numbers")[-1] == []


@pytest.mark.parametrize(
    "expression",
    [
        "32,765 - 1,577",  # another result
        "1,577 / 32,766",  # not quoted
        "1,577 / 32,765 * 1,000",
        "$1,577 $32,765",
        "1,577 / 32,765 $",
        "1,577 / 32,765 = 4.9%",
        "1,577 / 32,765 = 4.8",
        "1,577 / 32,765 = 4.8% = 4.8%",
        "1,577 / 32,765 =",
        "1,577 / 32,765 = 4.8% of sales",
        "1,577 / 32,765 = about 4.8%",
        "1,577 million / 32,765 billion",
        "1,577 million / 32,765",
        "1,577 / 32,765 / 3",
        "1,577 ** 1,577",
        "1,577 // 32,765",
        "1,577 / (32,765 - 32,765)",
        "(32,765 - 32,765) / (1,577 - 1,577)",
        "1,577",
        "1,577(32,765)",
        "1,577 32,765",
        "()",
        "",
        "__import__('os')",
        "1,577 / x",
        "(" * 5000,
        "1,577 + " + "0" * 100,
        "9" * 600 + " + 1,577",
    ],
)
def test_sum_that_does_not_check_out(expression):
    events = check(f"It was 4.8% {SALES} {CAPEX} [= {expression}].")
    assert fields(events, "sum", "expression") == []
    assert fields(events, "sentence", "numbers") == [["4.8"]]
    assert "".join(fields(events, "token", "text")) == "It was 4.8%."


@pytest.mark.parametrize(
    "answer",
    [
        f"It was 157,700 {CAPEX} [= 1,577 * 100].",
        f"It was 1.577 {CAPEX} [= 1,577 / 1,000].",
        f"It was 99 {CAPEX} [= 100 - 1].",
    ],
)
def test_sum_needs_two_quoted_numbers(answer):
    events = check(answer)
    assert fields(events, "sum", "expression") == []
    assert len(fields(events, "sentence", "numbers")[0]) == 1


def test_sums_of_percentages():
    options = {"passages": ["Margins were 60.3 and 59.3 percent"]}
    quote = '[1 "Margins were 60.3 and 59.3 percent"]'
    for answer in (
        "It rose 1.0 percentage points [= 60.3% - 59.3%]",
        "It rose 1.0 points [= 60.3 - 59.3]",
        "It rose 1.7% [= (60.3 - 59.3) / 59.3]",
        "It was 59.8% on average [= (60.3 + 59.3) / 2]",
        "It was 59.8% on average [= (60.3% + 59.3%) / 2]",
    ):
        assert flagged(f"{answer} {quote}.", **options) == []


def test_an_amount_beside_a_percentage():
    assert flagged(f"It was $20.8, 5% more {SALES} {CAPEX} [= 32,765 / 1,577].") == ["5"]


def test_sum_of_an_earlier_result():
    first = f"It was 4.8% {SALES} {CAPEX} [= 1,577 / 32,765]."
    last = 'The rest was 17.2% [1 "margins were 22.0 percent"] [= 22.0% - 4.8%].'
    assert flagged(f"{first} {last}") == []
    assert flagged(f"It was 4.8% {SALES}. {last}") == ["4.8", "17.2"]
    assert flagged(f"{first} {last}".replace("4.8%]", "4.81%]")) == ["17.2"]


@pytest.mark.parametrize(
    "claim, expression",
    [
        ("480%", "1,577 / 32,765 * 100"),
        ("0.05%", "1,577 / 32,765"),
        ("$4.8 billion", "1,577 / 32,765 * 100"),
        ("$34.3 million", "1.577 billion + 32.765 billion"),
        ("$34.3 million", "1.577 + 32.765"),
        ("$3.6 billion", "2 billion + 1.577 billion"),
    ],
)
def test_sum_of_another_size(claim, expression):
    passage = "1,577 and 32,765 or 1.577 billion and 32.765 billion"
    answer = f'It was {claim} [1 "{passage}"] [= {expression}].'
    events = check(answer, passages=[passage])
    assert fields(events, "sum", "expression") == []
    assert len(fields(events, "sentence", "numbers")[0]) == 1


def test_deeply_nested_sum():
    expression = "(" * 40 + "1,577 / 32,765" + ")" * 40
    events = check(f"It was 4.8% {SALES} {CAPEX} [= {expression}].")
    assert fields(events, "sum", "expression") == [expression]


def test_sum_with_another_result_than_stated():
    text = "Operating Activities 12,625\nInvesting Activities (2,765)"
    answer = (
        'It was $10,858 million [1 "Operating Activities 12,625"] '
        '[1 "Investing Activities (2,765)"] [= 12,625 - 2,765].'
    )
    assert flagged(answer, passages=[text]) == ["10,858"]


@pytest.mark.parametrize(
    "claim, expected",
    [
        ("$1,577 million", []),
        ("$1.577 billion", []),
        ("$1.6 billion", []),
        ("$1.6B", []),
        ("$1.7 billion", ["1.7"]),
        ("$1.7B", ["1.7"]),
        ("$8.7 billion", []),
        ("22%", []),
        ("22.0 percent", []),
        ("23%", ["23"]),
        ("2", ["2"]),
        ("2 and 2", ["2"]),
        ("$5 billion", []),
        ("$5 million", ["5"]),  # the quote says billion
        ("$2 billion", []),  # 1,577 in millions
        ("Rule 10b-5, Rule 12B-2 and Rule 13d-1", []),
        ("Item 4B, Note 6b, 401k and 3T", ["4", "6", "401", "3"]),
        ("99M users and 50K", ["99", "50"]),
        ("98M-99M users", ["98", "99"]),
        ("8,709M or 9B", []),
        ("99bn, 98mn, 97mm, 96x and 95bp", ["99", "98", "97", "96", "95"]),
        ("9.9x", ["9.9"]),
        ("9x", ["9"]),
        ("250bps", ["250"]),
        ("99.9bn", ["99.9"]),
        ("99.9B", ["99.9"]),
        ("99,999M", ["99,999"]),
        ("$99.9MM", ["99.9"]),
        ("$3M", ["3"]),
        ("8.7B, 8,709M and 1.6bn", []),
        ("from $31.7 to $32.8 billion", []),
        ("from 31.6 to 32.8 billion", ["31.6"]),
        ("$1.6, $1.4, and $32.8 billion, respectively", []),
        ("$1.6\u2013$1.7 billion", ["1.7"]),
        ("22 to 23%", ["23"]),
        ("in 2018 and $5 billion", []),
        ("7, $5 billion", []),
        ("$2.02 billion", ["2.02"]),  # not the year 2018 in millions
        ("in 3M's 10-K, 10\u2011K, Q4 and COVID-19", []),
        ("32,765, or 32,765", []),
        ("December 31,2018", []),
        ("December 31, 2018", []),
        ("31 December", []),
        ("December 30", ["30"]),
        ("March 12", ["12"]),  # a passage has "Marketing 12"
        ("$22 million", ["22"]),  # the quote says percent
        ("in FY2018", []),
        ("in FY2019", ["2019"]),
        ("a 12-month period", ["12"]),
        ("63 of them", ["63"]),  # only the page number in a header
        ("the 7 markets", []),  # in the question
        ("7 billion", ["7"]),
        ("item [2]", []),
        ("9" * 5000, ["9" * 5000]),
    ],
)
def test_numbers(claim, expected):
    quotes = (
        f'{SALES} {CAPEX} [1 "$ 31,657"] [2 "$1,373"] [1 "margins were 22.0 percent"] '
        '[3 "Total assets were 8,709 at December 31, 2018"] [3 "Grants of $5 billion"]'
    )
    assert flagged(f"It says {claim} {quotes}.", "What were the 7 markets?") == expected


def test_numbers_of_other_quotes():
    assert flagged(f"Sales were $32,765 million {SALES}. In short, 32,765.") == []
    assert flagged(f"Sales were $32,765 million. Yes {SALES}.") == ["32,765"]
    assert flagged('Sales were $32,765 million [1 "Sales of $ 32,765"].') == ["32,765"]
    assert flagged("Sales were 2018.", "What were 3M's FY2018 sales?", passages=[]) == []


@pytest.mark.parametrize(
    "text, expected",
    [
        ("22 to 23%", []),
        ("22-23%", []),
        ("22 and 23%", []),
        ("22, 23%", ["22"]),
        ("22 \u2013 23%", ["22"]),
    ],
)
def test_shared_percent_sign(text, expected):
    # only a percentage may be rounded to a whole number
    options = {"passages": ["22.4 and 23.4"]}
    assert flagged(f'It was {text} [1 "22.4 and 23.4"].', **options) == expected


def test_amount_before_a_percentage_in_a_row():
    row = "Other 503 \u2014 4.8 %"
    assert flagged(f'It was $503 million [1 "{row}"].', passages=[row]) == []


@pytest.mark.parametrize("space", [" ", "\n"])
def test_bracket_of_numbers_after_the_full_stop(space):
    events = check(f"It was 4.8%.{space}[1,577 / 32,765] {SALES} {CAPEX} It rose. [2] It fell.")
    assert fields(events, "sentence", "numbers") == [[], [], []]
    assert fields(events, "sentence", "no_source") == [False, True, True]
    assert fields(events, "token", "text") == [
        f"It was 4.8%.{space}[1,577 / 32,765]",
        " It rose. [2]",
        " It fell.",
    ]


@pytest.mark.parametrize(
    "answer, no_source",
    [
        (f"Sales rose {SALES}.\n[2018] was a good year.", [False, True]),
        (f"Sales rose {SALES}. [5%] is a lot.", [False, True]),
        (f"[1] sales rose {SALES}.\n[2] costs fell.\n[3] profit rose.", [False, True, True]),
        (f"It rose {SALES}. [2][3] It fell.", [False, True]),
        (f"It rose {SALES}. [2] [3]. It fell.", [False, True]),
        (f"It rose {SALES} [2] and fell.", [False]),
    ],
)
def test_no_sentence_hides_behind_a_bracket(answer, no_source):
    events = check(answer)
    assert fields(events, "sentence", "no_source") == no_source
    shown = "".join(fields(events, "token", "text"))
    assert shown == answer.replace(f" {SALES}", "")


def test_sum_before_its_quotes_stays_readable():
    events = check(f"It was 4.8% [1,577 / 32,765] {SALES} {CAPEX}.")
    assert "".join(fields(events, "token", "text")) == "It was 4.8% [1,577 / 32,765]."
    assert [event["type"] for event in events][-3:] == ["sum", "sentence", "done"]


def test_years_of_a_quoted_passage():
    options = {"passages": ["Sales 2018 2017\nTotal 32,765 31,657", "In 2016 it was 5"]}
    quote = '[1 "Total 32,765"]'
    assert flagged(f"It rose from 2017 {quote}, not 2016.", **options) == ["2016"]
    assert flagged('It rose from 2017 [1 "Total 5"].', **options) == ["2017"]


def test_numbers_in_headers():
    from app.citations import Checker
    from app.search import Hit

    header = "Plan 7 | page 9 | v3 | page 62 | Costs | Phase 4"
    checker = Checker("", [Hit(DOCUMENT, "a.pdf", 62, header, "", 1, None, 0)])
    checker.feed("It has 7, 9, 3 and 4 but 62.")
    assert checker.finish()[0]["numbers"] == ["3", "62"]  # v3 is a name


def test_rounded_numbers():
    options = {"passages": ["EPS of 8.89 and a rate of 22.4"]}
    quote = '[1 "EPS of 8.89 and a rate of 22.4"]'
    assert flagged(f"It was 8.9 and 22% {quote}.", **options) == []
    assert flagged(f"There were 9 at 8.8 and 23% {quote}.", **options) == ["9", "8.8", "23"]


def test_number_at_the_start():
    assert flagged("23.5 percent.") == ["23.5"]
    assert flagged("42.") == ["42"]
    assert flagged("1. It rose.\n2) It fell.") == []


ANSWER = 'Capex was $1,577 million in 2018 [2 "Total Company ... $ 1,577"]. It rose.'


@pytest.mark.parametrize("split", [None, list, lambda text: ["", *re.split(r"(?<= )", text)]])
def test_events_of_an_answer(split):
    assert check(ANSWER, split=split) == [
        {"type": "token", "text": "Capex was $1,577 million in 2018"},
        {
            "type": "citation",
            "number": 1,
            "document_id": str(DOCUMENT),
            "filename": "3M.pdf",
            "page": 62,
            "passage": 1,
            "pieces": ["Total Company", "$ 1,577"],
            "found": True,
        },
        {"type": "token", "text": "."},
        {"type": "sentence", "no_source": False, "numbers": []},
        {"type": "token", "text": " It rose."},
        {"type": "sentence", "no_source": True, "numbers": []},
        {"type": "done", "declined": False},
    ]


def test_text_is_not_held_back():
    from app.citations import Checker

    checker = Checker("", [])
    assert checker.feed("Capex w") == [{"type": "token", "text": "Capex w"}]
    assert checker.feed("as [") == [{"type": "token", "text": "as"}]
    assert checker.feed("sic") == [{"type": "token", "text": " [sic"}]


@pytest.mark.parametrize(
    "marker",
    [
        '[2, "Total Company"]',
        "[2: “Total Company”]",
        '[ 2 "Total Company" ]',
        '[2 "Total Company" = 5]',
    ],
)
def test_ways_to_write_a_marker(marker):
    events = check(f"Yes {marker}.")
    assert fields(events, "citation", "found") == [True]
    assert fields(events, "token", "text") == ["Yes", "."]


def test_brackets_and_quotes_inside_a_quote():
    text = 'The "own" plan [see note 3] and more] of it'
    events = check(f'Yes [1 "{text}"].', passages=[text])
    assert fields(events, "citation", "pieces") == [[text]]
    assert fields(events, "citation", "found") == [True]
    assert fields(events, "token", "text") == ["Yes", "."]


@pytest.mark.parametrize("space", [" ", "  \n", "\n\n"])
def test_marker_after_the_full_stop(space):
    events = check(f"Capex was 1,577.{space}{CAPEX}{space}{SALES}{space}It rose.")
    assert fields(events, "sentence", "no_source") == [False, True]
    assert fields(events, "sentence", "numbers") == [[], []]
    assert fields(events, "token", "text") == ["Capex was 1,577.", f"{space}It rose."]


def test_citation_numbers():
    events = check(f'A {CAPEX} b {SALES} c [2 “total company … $1,577”] d [1 "Total Company"].')
    assert fields(events, "citation", "number") == [1, 2, 1, 3]


def test_quote_that_is_not_there():
    events = check(
        'A [1 "Total Company"] [0 "Net sales"] [11 "Net sales"] [999 "Net sales"] [1 "..."].'
    )
    citations = [e for e in events if e["type"] == "citation"]
    assert [c["found"] for c in citations] == [False] * 5
    assert [c["page"] for c in citations] == [61, None, None, None, 61]
    assert [c["document_id"] for c in citations[1:4]] == [None] * 3
    assert fields(events, "sentence", "no_source") == [False]


@pytest.mark.parametrize(
    "rest",
    [
        " [",
        " [2",
        ' [2 "Total',
        ' [2 "Total Company"',
        " [= 1,577",
        ' [2 "' + "x" * 700 + '"]',
        " [= " + "1 + " * 200 + "1]",
        " [" + " " * 800 + "]",
        ' [2 "' + "x" * 5000,
    ],
)
def test_unfinished_or_overlong_marker(rest):
    assert check("It rose" + rest) == [
        {"type": "token", "text": "It rose"},
        {"type": "sentence", "no_source": True, "numbers": []},
        {"type": "done", "declined": False},
    ]


def test_text_goes_on_after_an_overlong_marker():
    events = check('It rose [2 "' + "x" * 900 + '"]. Then\n[2 "' + "x" * 900 + "\nit fell.")
    assert fields(events, "token", "text") == ["It rose.", " Then", "\nit fell."]


@pytest.mark.parametrize(
    "text",
    [
        "the [sic] plan",
        "a [2] b",
        "[...]",
        "[2, 3] x",
        "[[a]",
        "[2x]",
        "[1-3] b",
        "[2018 - 2019]",
        "[5%]",
    ],
)
def test_other_brackets_are_text(text):
    assert fields(check(text), "token", "text") == [text]


@pytest.mark.parametrize(
    "text",
    [
        "3M Inc. reported it",
        "Apple Inc. (Apple) reported it",
        "U.S. sales rose",
        "the U.S. Treasury",
        "it was $3.5 million",
        "it was No. 7",
        "on Dec. 31 it rose",
        "1. Sales rose",
        f"Sales {SALES} were 3.5% higher",
        "it owns brands, e.g. soap, i.e. cleaning",
        "it sells soap, tape, etc. and glue",
        "it was no. seven, No. seven, approx. five, vs. six and cf. page nine",
        "Lewis et al. showed it",
        "Lewis et al. (2020) showed it",
        "the cost (incl. tax) and incl. fees",
        "on Dec. the last it rose",
        "3M Inc. reported, as did Acme Ltd. in May",
        "Boeing (formerly Boeing Airplane Co.) reported it",
        "In the United States (U.S.) sales rose",
        "**Apple Inc.** reported it",
        "In the **U.S.** sales rose",
        "In the **U.S. Treasury** it rose",
        'It states that "the borrower shall ... pay all fees"',
        'The section "Why RAG?" explains it',
        "The brand (Yahoo!) grew",
        "Warner Bros. reported it",
        "NIKE, INC. REVENUES and ACME CORP. SALES rose",
        "Acme Pty. Ltd. and Acme Pty. reported it",
        "the avg. price, max. length, min. age and resp. the rest",
    ],
)
def test_one_sentence(text):
    assert len(fields(check(text), "sentence", "numbers")) == 1


@pytest.mark.parametrize(
    "text",
    [
        "It rose. It fell",
        "It rose! 3M fell",
        "It “rose.” It fell",
        "It rose\nit fell",
        "It rose. it fell",
        "It rose! it fell",
        "Is it 3.5? yes",
        "The company went bankrupt. it reported growth",
        "It “rose.” it fell",
        "It reached the max. The rest fell",
        "It sells soap, etc. The rest fell",
        "It was 3.5. It fell",
        "No. It fell",
        "**It rose.** It fell",
        "It didn't. It fell",
    ],
)
def test_two_sentences(text):
    assert len(fields(check(text), "sentence", "numbers")) == 2


@pytest.mark.parametrize(
    "text",
    [
        "The documents don't say.",
        "The documents don’t say.",
        " The documents do not say",
        "The documents don't say whether John Flannery is still the CEO.",
        "The documents don't say whether the case is still pending.",
        "The documents don't say whether the fine has been paid yet.",
        "The documents don't say whether a dividend was paid yet this year.",
        "The documents don't say whether the plant is still there.",
    ],
)
def test_declined(text):
    events = check(text, "What was 3M's revenue in 2023?")
    assert events[-2:] == [
        {"type": "sentence", "no_source": False, "numbers": []},
        {"type": "done", "declined": True},
    ]


def test_not_declined():
    events = check("The documents don't say. Capex was 5.")
    assert fields(events, "sentence", "no_source") == [False, True]
    assert events[-1]["declined"] is False
    assert fields(check("The documents don't say, but it rose."), "sentence", "no_source") == [True]
    assert check("") == [{"type": "done", "declined": False}]


def test_yes_and_no_need_no_source():
    events = check(f"Yes. It rose. No! {SALES} **No.**")
    assert fields(events, "sentence", "no_source") == [False, True, False, False]
    assert events[-1]["declined"] is False


def test_passage_numbers_are_not_claims():
    assert flagged("It rose [1-3], [2, 3] and [ 4 ] but [1999]") == ["1999"]


ROW_OF_DOLLARS = "$ 0 " * 400


@pytest.mark.parametrize(
    "answer",
    [
        "[" * 4000,
        '"' * 4000,
        '[2 "' * 1000,
        "[2" + " " * 4000,
        "[" + "1" * 4000,
        "1" * 4000,
        "1,111" * 800,
        "1 " * 2000,
        "[= " + "(" * 4000,
        "[= 0/0]" * 570,
        "[= " + "-" * 90 + "0+0]" * 1000,
        "$ 1 " * 700 + '[1 "' + "$ ... " * 9 + 'x"]' * 50,
        ('[1 "' + "0 ... " * 9 + 'x"]') * 60,
        '[1 "0"] [= 0 + 0] ' * 220,
        '[1 "0"] ' + "[0 + 0 + 365 + 1] " * 500,
        '[1 "[“0”] ' * 400,
        '[1 "[“0”]' + "[“0”]" * 700,
        '[1 "[“0”]' + '"[“]' * 900,
        "10b-" * 1000,
        "\n" * 4000,
        "Inc. A " * 570,
        "December 31 " * 330,
    ],
)
def test_hostile_answers_are_quick(answer):
    began = time.perf_counter()
    check(answer, split=list, passages=[ROW_OF_DOLLARS] * 10)
    assert time.perf_counter() - began < 2


def test_random_pieces_change_nothing():
    rng = random.Random(1)
    parts = [" ", "\n", ". ", "[", "]", '"', "…", "1,577", "[2 ", "[= ", "/", "Inc.", "It", CAPEX]
    for _ in range(300):
        answer = "".join(rng.choices(parts, k=30))
        cuts = sorted(rng.choices(range(len(answer) + 1), k=5))
        expected = check(answer)
        assert (
            check(
                answer,
                split=lambda text: [
                    text[a:b]
                    for a, b in zip([0, *cuts], [*cuts, None], strict=True)  # noqa: B023
                ],
            )
            == expected
        )
        assert expected[-1]["type"] == "done"


@pytest.mark.parametrize(
    "text",
    [
        "Net income 1,577\nNet income 310",
        "Net income 1,577\nTaxes 42\nNet income 310",
    ],
    ids=["next row", "one row between"],
)
def test_the_label_nearest_to_the_figure_is_taken(text):
    from app.citations import locate

    pieces = ["Net income", "310"]

    spans = locate(pieces, text)

    assert [text[a:b] for a, b in spans] == pieces
    assert spans[0][0] == text.rindex("Net income")


def test_of_equally_close_places_the_first_is_taken():
    from app.citations import locate

    assert locate(["Net income", "310"], "Net income 310\nNet income 310") == [(0, 10), (11, 14)]


@pytest.mark.parametrize(
    "pieces",
    [["2021", "Net income", "310"], ["2021", "Net", "income", "310"]],
    ids=["three", "four"],
)
def test_middle_labels_come_from_the_figures_row(pieces):
    from app.citations import locate

    text = "Year 2021 2020\nNet income 1,577 1,420\nNet income 310 295"

    spans = locate(pieces, text)

    assert [text[a:b] for a, b in spans] == pieces
    row = text.rindex("Net income")
    assert all(start >= row for start, _ in spans[1:])


@pytest.mark.parametrize(
    "marker",
    [
        '[1 "The label [“net”] denotes sales"]',
        '[1 "The label ["net"] denotes sales"]',
        '[1 "The label [“net”]"]',
        '[1 "label [so-called “net”] denotes"]',
    ],
)
def test_quotation_in_brackets_inside_a_quote(marker):
    passage = "The label [“net”] denotes sales. The label [so-called “net”] denotes nothing."
    events = check(f"Yes {marker}.", passages=[passage])
    assert fields(events, "citation", "found") == [True]
    assert fields(events, "citation", "pieces") == [[marker[4:-2]]]
    assert "".join(fields(events, "token", "text")) == "Yes."


@pytest.mark.parametrize(
    "rest",
    [
        " denotes sales. It rose.",
        ". It rose " + "very " * 300 + "much.",
        f". It rose {SALES}. It fell [= 1 + 1].",
        '. It rose [1 "label [“net”]. It fell.',
    ],
)
def test_marker_that_is_never_closed_swallows_no_more(rest):
    passage = "The label [“net”] denotes sales. Net sales $ 32,765"
    events = check(f'Yes [1 "label [“net”]{rest}', passages=[passage])
    shown = re.sub(r" \[(?:1 \"[^\]]*\"?|= 1 \+ 1)\]", "", rest)
    assert "".join(fields(events, "token", "text")) == f"Yes{shown}"


EIGHT_AND_THREE = ["Opening balance 8. Closing balance 3."]
BALANCES = '[1 "Opening balance 8"] [1 "Closing balance 3"]'


@pytest.mark.parametrize(
    "expression, shown",
    [
        ("3 - 8 = 5", []),
        ("8 - 3 = -5", []),
        ("3 - 8 = -5", ["3 - 8 = -5"]),
        ("3 - 8 = −5", ["3 - 8 = −5"]),
        ("8 - 3 = 5", ["8 - 3 = 5"]),
        ("3 - 8", ["3 - 8 = -5"]),
        ("8 - 3", ["8 - 3"]),
    ],
)
def test_a_sum_keeps_its_sign(expression, shown):
    events = check(f"It changed by 5 {BALANCES} [= {expression}].", passages=EIGHT_AND_THREE)
    assert fields(events, "sum", "expression") == shown
    assert fields(events, "sentence", "numbers") == [[] if shown else ["5"]]


@pytest.mark.parametrize(
    "claim, expression, result",
    [
        ("$31,188", "1,577 - 32,765", "-31,188"),
        ("$31,188 million", "$1,577 million - $32,765 million", "-$31,188 million"),
        ("95.2%", "1,577 / 32,765 - 1", "-0.9519"),
        ("95.2%", "(1,577 - 32,765) / 32,765 * 100", "-95.1869"),
    ],
)
def test_a_negative_result_is_shown(claim, expression, result):
    events = check(f"It fell by {claim} {SALES} {CAPEX} [= {expression}].")
    assert fields(events, "sum", "expression") == [f"{expression} = {result}"]
    assert fields(events, "sentence", "numbers") == [[]]


def test_a_negative_result_in_percent_is_shown():
    passage = "Margins were 60.3 and 59.3 percent"
    events = check(f'It fell 1.0 points [1 "{passage}"] [= 59.3% - 60.3%].', passages=[passage])
    assert fields(events, "sum", "expression") == ["59.3% - 60.3% = -1%"]


def test_a_negative_result_times_100_is_shown():
    passage = "Margins were 22.4% and 24.1%"
    answer = f'It fell 1.7 points [1 "{passage}"] [= (22.4% - 24.1%) * 100].'
    expected = ["(22.4% - 24.1%) * 100 = -1.7%"]
    assert fields(check(answer, passages=[passage]), "sum", "expression") == expected


@pytest.mark.parametrize(
    "result, sales, second, accepted",
    [
        ("$4,862 million", "Sales 32,765", "4,862 / 32,765", True),
        ("$4,862 million", "Sales 32,765", "4,862 million / 32,765 million", True),
        ("$4,862 million", "Sales $32,765 million", "4,862 / 32,765", True),
        ("4,862", "Sales 32,765", "4,862 / 32,765", True),
        ("$4.862 billion", "Sales 32,765", "4.862 / 32,765", False),
        ("$4,862 million", "Sales $32,765 billion", "4,862 / 32,765", False),
        ("$4,862 million", "Sales 32,765", "4,862 + 4,862", False),
    ],
)
def test_a_result_is_used_again(result, sales, second, accepted):
    passage = f"Operations 6,439 Spending 1,577 {sales}"
    answer = (
        f'FCF was {result} [1 "Operations 6,439"] [1 "Spending 1,577"] [= 6,439 - 1,577], '
        f'or 14.8% of sales, half of 9,724 [1 "{sales}"] [= {second}].'
    )
    sums = fields(check(answer, passages=[passage]), "sum", "expression")
    assert sums == ["6,439 - 1,577", *([second] if accepted else [])]


def test_a_guessed_unit_stays_a_guess():
    passage = "Operations 6,439 Spending 1,577 Sales 32,765"
    first = 'FCF was $4,862 million [1 "Operations 6,439 Spending 1,577"] [= 6,439 - 1,577], '
    second = 'with sales $37,627 {} [1 "Sales 32,765"] [= 4,862 + 32,765].'
    assert flagged(first + second.format("million"), passages=[passage]) == []
    assert flagged(first + second.format("billion"), passages=[passage]) == ["37,627"]


@pytest.mark.parametrize(
    "passage, claim, expression, accepted",
    [
        ("$3 million and $4 billion", "$7 billion", "3 + 4", False),
        ("$3 million and $4 billion", "7", "3 + 4", False),
        ("$3 million and 4", "$7 million", "3 + 4", False),
        ("$2 million and $100 billion", "102", "2 + 100", False),
        ("$3 million and $4 billion or 4", "$7 million", "3 + 4", False),
        ("$3 million and $4 million or 4", "$7 million", "3 + 4", True),
        ("$3 million and $4 million", "$7 billion", "3 + 4", False),
        ("3 and 4", "$7 billion", "3 + 4", True),
        ("2021 and 2018", "3 years", "2021 - 2018", True),
        ("2021 and (in millions) 3", "2024", "2021 + 3", True),
        ("5 people and 22 employees", "27", "5 + 22", True),
        ("5 people and 22 employees", "$27 billion", "5 + 22", False),
        ("5 people and 22 employees", "$27 billion", "$5 billion + $22 billion", False),
        ("(in millions) 3 and 4", "$7 million", "3 + 4", True),
        ("(in millions) 3 and 4", "$7 billion", "3 + 4", False),
        ("(in millions) 3 and 4", "$7 billion", "3 billion + 4 billion", False),
        ("(in millions) 3 and $4 million", "$7 million", "3 + 4", True),
        ("(in millions) 3 and $4 billion", "7", "3 + 4", False),
        ("(in millions) 300 and 20 people", "$15 million", "300 / 20", True),
        ("$300 million and 22.0 percent", "66", "300 * 22.0 / 100", True),
        ("$300 million and 22.0 percent", "$66 million", "300 * 22.0%", True),
        ("$300 million and 22 employees", "$66 million", "300 * 22%", False),
        ("60.3% and 59.3%", "$1.0 billion", "60.3 - 59.3", False),
        ("8", "16", "8 + 8", False),
        ("8 then 8", "16", "8 + 8", True),
        ("626M and 110M", "516 million", "626M - 110M", True),
    ],
)
def test_units_and_places_of_a_sum(passage, claim, expression, accepted):
    events = check(f'It was {claim} [1 "{passage}"] [= {expression}].', passages=[passage])
    assert bool(fields(events, "sum", "expression")) == accepted


def test_one_number_quoted_twice_from_one_place():
    options = {"passages": ["Opening balance 8", "Closing balance 8"]}
    first, second = '[1 "Opening balance 8"]', '[2 "Closing balance 8"]'
    assert flagged(f"It was 16 {first} {first} [= 8 + 8].", **options) == ["16"]
    assert flagged(f"It was 16 {first} {second} [= 8 + 8].", **options) == []


def test_growth_uses_one_number_twice():
    answer = f'It rose 14.9% {CAPEX} [2 "$1,373"] [= (1,577 - 1,373) / 1,373].'
    assert fields(check(answer), "sum", "expression") == ["(1,577 - 1,373) / 1,373"]


@pytest.mark.parametrize(
    "claim, quote, passage, expected",
    [
        # a number that counts something
        ("$5 billion", "We employ 5 people", None, ["5"]),
        ("$5", "We employ 5 people", None, ["5"]),
        ("5 people", "We employ 5 people", None, []),
        ("22%", "There were 22 employees", None, ["22"]),
        ("22%", "There were 22", "There were 22 employees", ["22"]),
        ("22%", "There were 22", "There were 22\nemployees", ["22"]),
        ("94 thousand people", "employed 93,516 people", None, []),
        ("$5 billion and 5%", "Sales 5", None, []),
        ("$5 billion and 5%", "Sales were 5 in 2018", None, []),
        ("$5 billion", "Sales were 5 bn", None, []),
        ("$5 billion", "Sales were 5 billion euros", None, []),
        # a percentage
        ("22 employees", "The margin was 22%", None, ["22"]),
        ("22 employees", "The margin was 22.0 percent", None, ["22"]),
        ("22 percent", "The margin was 22%", None, []),
        ("22-percent margin", "The margin was 22%", None, []),
        ("23-percent margin", "The margin was 22%", None, ["23"]),
        ("from 24.1 in 2017 to 22.4 percent", "2017 24.1 % 22.4 %", None, []),
        ("from 24.2 to $24.1 or 24.1 million", "24.1 %", None, ["24.2", "24.1"]),
        ("44.5%", "a score of 44.5 exact match", None, []),
        ("44.0% or $44.0", "a score of 44.0 exact match", None, ["44.0"]),
        # the passage's own unit
        ("$8.7 billion", "Assets 8,709", "(in millions) Assets 8,709", []),
        ("$8.7 million", "Assets 8,709", "(in millions) Assets 8,709", ["8.7"]),
        ("$8.7 million", "Assets 8,709", "(Millions)\nAssets 8,709", ["8.7"]),
        ("$8.7 billion", "Assets 8,709", "$ in thousands\nAssets 8,709", ["8.7"]),
        ("$8.7 million", "Assets 8,709", "$ in thousands\nAssets 8,709", []),
        ("$8.7 billion", "Assets 8,709", "(₹ crore) (Millions of dollars) Assets 8,709", []),
        ("$8.7 trillion", "Assets 8,709", "(in millions) (in billions) Assets 8,709", []),
        ("$8.7 million", "Assets 8,709", "(in millions) (in billions) Assets 8,709", ["8.7"]),
        ("$8.7 million", "Assets 8,709", "Used in millions of homes. Assets 8,709", []),
        ("$8,709", "Assets 8,709", "(in millions) Assets 8,709", []),
        ("$8.7 million", "Assets 8,709", None, []),
        # written out
        ("230,747,000", "Members 230,747", "(in thousands) Members 230,747", []),
        ("230,747,000", "Members 230,747", "(in millions) Members 230,747", ["230,747,000"]),
        ("230,747,000", "Members 230,747", None, []),
        ("230,748,000 or 230,747,100", "Members 230,747", None, ["230,748,000", "230,747,100"]),
        ("5,000,000", "We employ 5 people", None, ["5,000,000"]),
        ("2,018,000", "Members in 2018", None, ["2,018,000"]),
        # letters after a number
        ("626M and 626 million parameters", "a total of 626M trainable", None, []),
        ("99M", "It fell", "It fell. The 99M label", []),
        ("$99 million", "The 99M label", None, []),
    ],
)
def test_what_a_quoted_number_supports(claim, quote, passage, expected):
    answer = f'It was {claim} [1 "{quote}"].'
    assert flagged(answer, passages=[passage or quote]) == expected


def test_names_with_a_letter():
    answer = f"It names 3M, 10-K, 401k and Item 1B {SALES}."
    assert flagged(answer) == ["401", "1"]
    assert flagged(answer, "What do Item 1B and the 401k plan say?") == []
    assert flagged(answer, passages=[*PASSAGES, "Item 1B. The 401k plan"]) == []
    # the name of a company in the question isn't three million
    assert flagged('It was $3 million [1 "3M Company"].', "3M?", passages=["3M Company"]) == ["3"]


def test_days_of_a_month():
    options = {"passages": ["It closed July 19.", "It rose."]}
    assert flagged('It closed July 19 [2 "It rose"].', **options) == ["19"]
    assert flagged('It closed July 19 [1 "It closed"].', **options) == []
    assert flagged('Yes [1 "It closed"]. It was July 19.', **options) == []
    assert flagged('It closed July 19 [1 "It opened"].', **options) == ["19"]
    assert flagged("It closed July 19.", "What closed on 19 July?", **options) == []


def test_lower_case_starts_a_sentence():
    passage = "The company reported revenue growth"
    answer = f'The company went bankrupt. it reported revenue growth [1 "{passage}"].'
    events = check(answer, passages=[passage])
    assert fields(events, "sentence", "no_source") == [True, False]


@pytest.mark.parametrize("word", "but however although though yet still".split())
def test_a_claim_is_not_a_refusal(word):
    events = check(f"The documents don't say whether it failed {word} it definitely did.")
    assert fields(events, "sentence", "no_source") == [True]
    assert events[-1]["declined"] is False
