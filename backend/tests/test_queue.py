import asyncio

import psycopg
import pytest

from app import queue
from app.passages import Passage


def batch(page=1, vector=None):
    return [(Passage(page, 0, "header", "text"), vector or [0.1] * 384)]


async def claim(pool):
    return await queue.claim(pool, lease_seconds=60, max_attempts=3)


async def sql(pool, query, *params):
    async with pool.connection() as conn:
        cursor = await conn.execute(query, params)
        return await cursor.fetchall() if cursor.description else None


async def expire(pool, document_id):
    await sql(
        pool,
        "UPDATE documents SET lease_expires_at = now() - interval '1 second' WHERE id = %s",
        document_id,
    )


async def state(pool, document_id):
    (row,) = await sql(
        pool,
        "SELECT status, pages_done, page_count, attempts, error, lease_token, lease_expires_at"
        " FROM documents WHERE id = %s",
        document_id,
    )
    return row


async def passage_pages(pool):
    return [page for (page,) in await sql(pool, "SELECT page FROM passages ORDER BY page")]


async def all_connections(pool):
    """Open every connection first, so that calls made together really do overlap."""
    await pool.resize(5, 5)
    await pool.wait()


async def test_claims_oldest_first_and_only_once(pool, make_document):
    newer = await make_document(status="queued")
    older = await make_document(status="queued")
    age = "UPDATE documents SET run_after = run_after - interval '1 hour' WHERE id = %s"
    await sql(pool, age, older)

    first = await claim(pool)

    assert (first.document_id, first.pages_done, first.filename) == (older, 0, "a.pdf")
    await sql(pool, "UPDATE documents SET status = 'queued', attempts = 0")
    await all_connections(pool)
    leases = await asyncio.gather(*(claim(pool) for _ in range(5)))
    assert sorted(lease.document_id for lease in leases if lease) == sorted([older, newer])
    assert leases.count(None) == 3


async def test_a_document_put_back_lets_the_others_go_first(pool, make_document):
    first = await make_document(status="queued")
    second = await make_document(status="queued")
    lease = await claim(pool)
    assert lease.document_id == first
    await queue.retry_later(pool, lease, 0, count_attempt=False)

    assert (await claim(pool)).document_id == second
    assert (await claim(pool)).document_id == first


async def test_claim_skips_rows_locked_by_others(pool, make_document):
    exhausted = await make_document(status="queued")
    await sql(pool, "UPDATE documents SET attempts = 3")
    busy = await make_document(status="queued")
    free = await make_document(status="queued")

    async with pool.connection() as conn:
        await conn.execute(
            "SELECT 1 FROM documents WHERE id = ANY(%s) FOR UPDATE", [[exhausted, busy]]
        )
        lease = await asyncio.wait_for(claim(pool), 5)

    assert lease.document_id == free


async def test_claims_at_once_with_exhausted_documents(pool, make_document):
    for _ in range(5):
        await make_document(status="queued")
    await sql(pool, "UPDATE documents SET attempts = 3")
    await all_connections(pool)

    assert await asyncio.gather(*(claim(pool) for _ in range(5))) == [None] * 5
    assert await sql(pool, "SELECT DISTINCT status FROM documents") == [("failed",)]


async def test_expired_document_is_never_claimed(pool, visitor, make_document):
    _, visitor_id = await visitor()
    await make_document(visitor_id, status="queued", expired=True)

    assert await claim(pool) is None


async def test_expired_lease_is_claimed_again(pool, make_document):
    await make_document(status="queued")
    first = await claim(pool)
    await queue.save_batch(pool, first, batch(), 8, 20, 60)
    assert await claim(pool) is None
    await expire(pool, first.document_id)

    second = await claim(pool)

    assert second.document_id == first.document_id
    assert second.token != first.token
    assert second.pages_done == 8


async def test_expired_lease_nobody_took_can_still_write(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    await expire(pool, lease.document_id)

    await queue.renew(pool, lease, 60)

    assert await claim(pool) is None  # the lease is in the future again


async def assert_lost(pool, lease):
    for write in (
        queue.renew(pool, lease, 60),
        queue.save_batch(pool, lease, batch(page=9), 9, 20, 60),
        queue.finish(pool, lease),
        queue.fail(pool, lease, "no"),
        queue.retry_later(pool, lease, 0, True),
    ):
        with pytest.raises(queue.LeaseLost):
            await write


async def test_slow_worker_cannot_write(pool, make_document):
    await make_document(status="queued")
    slow = await claim(pool)
    await expire(pool, slow.document_id)
    fast = await claim(pool)
    await assert_lost(pool, slow)  # while the other one works
    await queue.save_batch(pool, fast, batch(), 1, 1, 60)
    await queue.finish(pool, fast)
    finished = await state(pool, fast.document_id)

    await assert_lost(pool, slow)

    assert finished == ("ready", 1, 1, 0, None, None, None)
    assert await state(pool, fast.document_id) == finished
    assert await passage_pages(pool) == [1]


async def test_write_waits_for_a_claim_in_progress(pool, database_url, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    async with await psycopg.AsyncConnection.connect(database_url) as other:
        await other.execute("UPDATE documents SET lease_token = gen_random_uuid()")
        write = asyncio.create_task(queue.save_batch(pool, lease, batch(), 1, 1, 60))
        done, _ = await asyncio.wait({write}, timeout=0.5)
        assert not done
        await other.commit()

    with pytest.raises(queue.LeaseLost):
        await write
    assert await passage_pages(pool) == []


async def test_deleted_document_is_lost(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    await sql(pool, "DELETE FROM documents")

    await assert_lost(pool, lease)


async def test_batch_is_all_or_nothing(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    before = await state(pool, lease.document_id)

    with pytest.raises(psycopg.DataError):
        await queue.save_batch(pool, lease, batch(1) + batch(2, [0.1] * 3), 2, 20, 60)

    assert await passage_pages(pool) == []
    assert await state(pool, lease.document_id) == before


async def test_saving_progress_resets_attempts(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    await expire(pool, lease.document_id)
    lease = await claim(pool)
    await expire(pool, lease.document_id)

    await queue.save_batch(pool, lease, [], 8, 20, 60)  # blank pages are progress too

    status, pages_done, page_count, attempts, _, _, _ = await state(pool, lease.document_id)
    assert (status, pages_done, page_count, attempts) == ("processing", 8, 20, 0)
    assert await claim(pool) is None  # saving renewed the lease


async def test_three_attempts_without_progress_fail(pool, make_document, caplog):
    await make_document(status="queued")
    for _ in range(3):
        lease = await claim(pool)
        await expire(pool, lease.document_id)

    assert await claim(pool) is None

    status, _, _, _, error, token, expires = await state(pool, lease.document_id)
    assert (status, error) == ("failed", "This PDF could not be processed.")
    assert f"{lease.document_id} failed: {error}" in caplog.text
    assert (token, expires) == (None, None)


async def test_fail_keeps_the_passages(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)
    await queue.save_batch(pool, lease, batch(), 1, 2, 60)

    await queue.fail(pool, lease, "Too long.")

    assert await state(pool, lease.document_id) == ("failed", 1, 2, 0, "Too long.", None, None)
    assert await passage_pages(pool) == [1]


async def test_retry_later_waits_and_can_skip_counting(pool, make_document):
    await make_document(status="queued")
    lease = await claim(pool)

    await queue.retry_later(pool, lease, 60, count_attempt=False)

    assert await state(pool, lease.document_id) == ("queued", 0, None, 0, None, None, None)
    assert await claim(pool) is None
    await sql(pool, "UPDATE documents SET run_after = now()")
    lease = await claim(pool)
    await queue.retry_later(pool, lease, 0, count_attempt=True)
    assert (await state(pool, lease.document_id))[3] == 1
    lease = await claim(pool)
    await sql(pool, "UPDATE documents SET attempts = 0")
    await queue.retry_later(pool, lease, 0, count_attempt=False)
    assert (await state(pool, lease.document_id))[3] == 0  # never below 0


async def test_clean_up_deletes_expired_but_not_shared(pool, visitor, make_document):
    _, recent = await visitor()
    _, gone = await visitor()
    await sql(
        pool, "UPDATE visitors SET last_seen_at = now() - interval '31 days' WHERE id = %s", gone
    )
    shared = await make_document()
    kept = await make_document(recent)
    await make_document(recent, expired=True)
    await sql(
        pool,
        "INSERT INTO usage_events (ip_hash, kind, created_at) VALUES"
        " ('a', 'upload', now() - interval '25 hours'),"
        " ('b', 'upload', now() - interval '23 hours')",
    )

    await queue.clean_up(pool)

    assert {id for (id,) in await sql(pool, "SELECT id FROM documents")} == {shared, kept}
    assert await sql(pool, "SELECT id FROM visitors") == [(recent,)]
    assert await sql(pool, "SELECT ip_hash FROM usage_events WHERE kind = 'upload'") == [(b"b",)]


@pytest.mark.parametrize(
    ("status", "expired", "expected"),
    [
        ("queued", False, True),
        ("processing", False, True),
        ("ready", False, False),
        ("failed", False, False),
        ("queued", True, False),
    ],
)
async def test_work_left_for_later(pool, visitor, make_document, status, expired, expected):
    _, visitor_id = await visitor()
    assert not await queue.has_unfinished(pool)
    document_id = await make_document(visitor_id, status=status, expired=expired)
    await sql(  # nothing that could be claimed now
        pool,
        "UPDATE documents SET run_after = now() + interval '1 hour',"
        " lease_expires_at = now() + interval '1 hour' WHERE id = %s",
        document_id,
    )

    assert await queue.has_unfinished(pool) == expected
