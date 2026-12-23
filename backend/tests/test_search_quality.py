"""Can search find the page that holds an answer, with the real local embedding model?

Two invented annual reports that word things alike, as real filings of one industry do.
"""

from pgvector import Vector

from app.embed import embed
from app.passages import split_page
from app.pdf import PdfReader
from app.search import search
from tests.pdfs import make_pdf

NORTHWIND = [
    """Letter to Shareholders
This was a year of steady progress for Northwind Freight. Customers asked for
reliability before anything else, and we answered by running fewer, fuller routes.
I am grateful to every driver, dispatcher and mechanic who made that happen.
We enter the new year with a stronger balance sheet and a clear plan.""",
    """Business Overview
Northwind Freight moves refrigerated and dry goods by road across twelve states.
Our fleet consists of 1,840 tractors and 4,200 trailers, served by 31 terminals.
Grocery chains and food producers account for most of our shipments.
We compete mainly on punctuality and on the condition in which cargo arrives.""",
    """Risk Factors
Our results depend on the price of diesel fuel, which can change quickly.
A shortage of qualified drivers could leave equipment idle and raise wages.
Severe winter weather can close highways and delay deliveries.
An attack on our computer systems could interrupt dispatch for several days.""",
    """Selected Financial Data
Amounts in millions of dollars           2018        2017
Operating revenue                       2,417       2,188
Salaries and wages                        801         744
Fuel expense                              396         351
Operating income                          212         179
Net income                                143         118""",
    """Liquidity and Capital Resources
Cash from operations was our main source of funds during the year.
Capital expenditure was 318 million dollars, mostly for replacement tractors.
We had 250 million dollars undrawn under our revolving credit facility,
which matures in March 2023. We believe these resources are sufficient.""",
    """Legal Proceedings
In May a former contractor filed a class action in California alleging that
drivers were wrongly classified as independent and denied meal breaks.
We dispute the claims. Case number NW-44817 is scheduled for trial next autumn.
No provision has been recorded because a loss is not considered probable.""",
    """Human Capital
We employed 9,650 people at the end of the year, of whom 6,900 were drivers.
Turnover among drivers fell after we raised pay and guaranteed weekends at home.
Every new hire completes four weeks of paid training with an experienced mentor.
Women held 27 percent of management positions.""",
    """Environmental Matters
We aim to cut greenhouse gas emissions per mile by a quarter before 2030.
Aerodynamic skirts and idle limiters are now fitted to most of the fleet.
Twenty battery electric yard trucks entered service at our busiest terminals.
Two sites are being cleaned up after leaks from old underground fuel tanks.""",
]

MERIDIAN = [
    """Letter to Shareholders
This was a year of solid progress for Meridian Instruments. Customers asked for
precision before anything else, and we answered by focusing on fewer, better products.
I am grateful to every engineer, assembler and service technician who made that happen.
We enter the new year with a stronger balance sheet and a clear plan.""",
    """Business Overview
Meridian Instruments designs sensors and test equipment for laboratories and factories.
We operate 5 manufacturing plants and sell in more than forty countries.
Universities and drug makers account for most of our orders.
We compete mainly on measurement accuracy and on the quality of our support.""",
    """Risk Factors
Our results depend on the price of specialty metals, which can change quickly.
A shortage of semiconductor parts could stop assembly lines and raise costs.
New tariffs may make our products less attractive abroad.
A single factory in Penang makes all of our optical detectors, so a fire or flood
there would halt shipments of several product lines.""",
    """Selected Financial Data
Amounts in millions of dollars           2018        2017
Net sales                               1,306       1,244
Cost of goods sold                        588         571
Research and development                  141         122
Operating income                          233         226
Net income                                171         160""",
    """Liquidity and Capital Resources
Cash from operations was our main source of funds during the year.
Capital expenditure was 74 million dollars, mostly for a new calibration lab.
We had 400 million dollars undrawn under our revolving credit facility,
which matures in June 2024. We believe these resources are sufficient.""",
    """Legal Proceedings
In August a competitor sued us in Delaware, saying that our spectrometer line
infringes two of its patents. We dispute the claims and have asked the patent
office to review both. Case number MI-20933 is scheduled for a hearing in spring.
No provision has been recorded because a loss is not considered probable.""",
    """Dividends and Share Repurchases
The board raised the quarterly dividend to 42 cents per share in October.
We bought back 3.1 million shares for 190 million dollars during the year.
About 310 million dollars remains authorised for further purchases.
Future payments depend on earnings and on the decision of the directors.""",
    """Acquisitions
In July we acquired Calder Optics, a maker of infrared cameras, for 265 million
dollars in cash. The purchase added 180 employees and a design centre in Ottawa.
Goodwill of 151 million dollars reflects the skills of the team that joined us.
Calder contributed 38 million dollars of sales after the closing date.""",
]

REPORTS = {"Northwind 2018.pdf": NORTHWIND, "Meridian 2018.pdf": MERIDIAN}
NORTH, MERI = REPORTS

# (question, report, page that holds the answer, whether it shares no word with that page)
QUESTIONS = [
    ("Is hacking a worry for scheduling?", NORTH, 3, True),
    ("How is the haulier shrinking its carbon footprint?", NORTH, 8, True),
    ("Did the firm buy another company?", MERI, 8, True),
    ("Why might the Malaysian site matter so much?", MERI, 3, True),
    ("What happens in NW-44817?", NORTH, 6, False),
    ("What is the 310 million dollars?", MERI, 7, False),
    ("Who has 1,840 tractors?", NORTH, 2, False),
    ("What was Northwind's fuel expense in 2017?", NORTH, 4, False),
    ("When does Meridian's revolving credit facility mature?", MERI, 5, False),
    ("How much did Meridian pay for Calder Optics?", MERI, 8, False),
]


async def load(pool, make_document, settings, tmp_path):
    """Read and split the PDFs as the worker does, without the queue."""
    reader = PdfReader(timeout_seconds=60)
    documents, passages = {}, []
    try:
        for filename, pages in REPORTS.items():
            path = tmp_path / filename
            path.write_bytes(make_pdf(pages))
            document_id = documents[filename] = await make_document()
            async with pool.connection() as conn:
                await conn.execute(
                    "UPDATE documents SET filename = %s WHERE id = %s", [filename, document_id]
                )
            for page, text in enumerate(reader.read_pages(path, 0, len(pages)), 1):
                passages += [(document_id, p) for p in split_page(text, page, filename)]
    finally:
        reader.close()

    vectors = await embed([f"{p.header}\n{p.text}" for _, p in passages], settings)
    async with pool.connection() as conn:
        await conn.cursor().executemany(
            "INSERT INTO passages (document_id, page, position, header, text, embedding)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            [
                (document_id, p.page, p.position, p.header, p.text, Vector(v))
                for (document_id, p), v in zip(passages, vectors, strict=True)
            ],
        )
    return documents


async def test_the_proof_page_is_in_the_top_five(pool, make_document, settings, tmp_path):
    documents = await load(pool, make_document, settings, tmp_path)
    vectors = await embed([question for question, *_ in QUESTIONS], settings)

    missed, shared_a_word = [], []
    async with pool.connection() as conn:
        for (question, filename, page, no_shared_word), vector in zip(
            QUESTIONS, vectors, strict=True
        ):
            hits = await search(conn, list(documents.values()), question, vector, limit=5)
            proof = [h for h in hits if (h.document_id, h.page) == (documents[filename], page)]
            print(question, [(h.filename[:5], h.page, h.vector_rank, h.keyword_rank) for h in hits])
            if not proof:
                missed.append(question)
            elif no_shared_word and proof[0].keyword_rank is not None:
                shared_a_word.append(question)

    assert missed == []
    assert shared_a_word == []
