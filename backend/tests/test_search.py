from math import cos, sin

from pgvector import Vector

from app.search import search


def at(angle):
    """A unit vector. The larger the angle, the further from at(0)."""
    return [cos(angle), sin(angle)] + [0.0] * 382


async def add(pool, document_id, *passages):
    """Each passage is (text, angle). Page numbers follow the order, from 1."""
    async with pool.connection() as conn:
        await conn.cursor().executemany(
            "INSERT INTO passages (document_id, page, position, header, text, embedding)"
            " VALUES (%s, %s, 7, 'header', %s, %s)",
            [
                (document_id, page, text, Vector(at(a)))
                for page, (text, a) in enumerate(passages, 1)
            ],
        )


async def find(pool, document_ids, question, limit=10):
    async with pool.connection() as conn:
        return await search(conn, document_ids, question, at(0), limit)


async def test_merges_both_searches(pool, make_document):
    document_id = await make_document()
    await add(
        pool,
        document_id,
        ("first by meaning", 0.0),
        ("second in both, turbine once among a few other words", 0.01),
        ("turbine turbine turbine", 1.5),
        # enough to push the best keyword match out of the 30 nearest
        *[("filler", 0.02 + i / 1000) for i in range(30)],
    )

    hits = await find(pool, [document_id], "turbine")

    ranks = {hit.page: (hit.vector_rank, hit.keyword_rank) for hit in hits}
    assert hits[0].page == 2
    assert ranks[2] == (2, 2)
    assert ranks[1] == (1, None)
    assert ranks[3] == (None, 1)
    assert (hits[0].document_id, hits[0].filename, hits[0].position, hits[0].header) == (
        document_id,
        "a.pdf",
        7,
        "header",
    )
    assert hits[0].text == "second in both, turbine once among a few other words"


async def test_any_word_is_enough(pool, make_document):
    document_id = await make_document()
    await add(pool, document_id, ("Total expenditure rose.", 1.0), ("Nothing here.", 0.0))

    hits = await find(pool, [document_id], "capital expenditure in 2018")

    assert {hit.page: hit.keyword_rank for hit in hits} == {1: 1, 2: None}


async def test_question_without_searchable_words(pool, make_document):
    document_id = await make_document()
    await add(pool, document_id, ("what is it", 1.0), ("Revenue.", 0.0))

    for question in ["what is it?", "???", ""]:
        hits = await find(pool, [document_id], question)

        assert [(hit.page, hit.vector_rank, hit.keyword_rank) for hit in hits] == [
            (2, 1, None),
            (1, 2, None),
        ]


async def test_quotes_and_backslashes_in_a_question(pool, make_document):
    document_id = await make_document()
    await add(pool, document_id, ("Revenue.", 0.0))

    for question in [
        r"C:\temp\new revenue",
        r"example.com/a\b'c revenue",
        "it's | & ! : * ( revenue",
    ]:
        assert (await find(pool, [document_id], question))[0].keyword_rank == 1


async def test_only_the_given_documents(pool, make_document):
    listed, other = await make_document(), await make_document()
    await add(pool, listed, ("Nothing here.", 1.0))
    await add(pool, other, ("turbine turbine", 0.0))

    hits = await find(pool, [listed], "turbine")

    assert [hit.document_id for hit in hits] == [listed]
    assert await find(pool, [], "turbine") == []


async def test_order_is_stable(pool, make_document):
    document_id = await make_document()
    await add(pool, document_id, *[("the same turbine", 0.5)] * 8)

    for _ in range(10):
        assert [hit.page for hit in await find(pool, [document_id], "turbine", limit=5)] == [
            1,
            2,
            3,
            4,
            5,
        ]
