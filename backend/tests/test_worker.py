import asyncio
import tempfile
import time

import psycopg
import pymupdf
import pytest
from pdfs import make_pdf
from psycopg.conninfo import make_conninfo

from app import queue, worker
from app.embed import ProviderUnavailable, embed
from app.pdf import PdfReader
from app.queue import claim
from tests.fake_ai import vector


@pytest.fixture(autouse=True)
def no_files_left(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    yield
    assert [path.name for path in tmp_path.iterdir() if path != queue._wake_file()] == []


@pytest.fixture
def reader():
    reader = PdfReader(timeout_seconds=20)
    yield reader
    reader.close()


@pytest.fixture
def configure(settings):
    def make(base_url, **overrides):
        values = {
            "embed_backend": "cloudflare",
            "cloudflare_base_url": base_url,
            "cloudflare_account_id": "test-account",
            "cloudflare_api_token": "test-token",
            "pages_per_batch": 5,
            "database_url": make_conninfo(settings.database_url, application_name="worker"),
        }
        return settings.model_copy(update=values | overrides)

    return make


@pytest.fixture
def work(pool, reader):
    """`await work(settings)` claims one document and processes it."""

    async def run_one(settings):
        lease = await claim(pool, settings.lease_seconds, settings.max_attempts)
        wait = worker.ProviderWait(worker.PROVIDER_RETRY_SECONDS)
        await worker.process(pool, lease, reader, settings, wait)
        return lease

    return run_one


@pytest.fixture
async def running(monkeypatch):
    """`running(settings)` starts the whole loop in this process."""
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)
    tasks = []

    def start(settings):
        tasks.append(asyncio.create_task(worker.run(settings)))
        return tasks[-1]

    yield start
    for task in tasks:
        task.cancel()
        await asyncio.wait_for(task, 5)


async def sql(pool, query, *params):
    async with pool.connection() as conn:
        cursor = await conn.execute(query, params)
        return await cursor.fetchall() if cursor.description else None


async def state(pool):
    [row] = await sql(pool, "SELECT status, pages_done, page_count, attempts, error FROM documents")
    return row


async def passage_pages(pool):
    return [page for (page,) in await sql(pool, "SELECT page FROM passages ORDER BY id")]


async def wait_for(pool, query):
    async with asyncio.timeout(20):
        while not await sql(pool, query):
            await asyncio.sleep(0.02)


async def test_document_becomes_ready(pool, add_pdf, fake_ai, configure, work):
    await add_pdf(make_pdf([f"Text of page {n}" for n in range(1, 13)]))

    await work(configure(fake_ai()))

    assert await state(pool) == ("ready", 12, 12, 0, None)
    rows = await sql(pool, "SELECT page, header, text, embedding FROM passages ORDER BY id")
    assert [(page, text) for page, _, text, _ in rows] == [
        (n, f"Text of page {n}") for n in range(1, 13)
    ]
    for page, header, text, embedding in rows:
        assert header.startswith(f"secret-name | page {page}")
        assert embedding.to_list() == pytest.approx(vector(f"{header}\n{text}"), abs=1e-6)


async def test_blank_pages_are_skipped_but_counted(pool, add_pdf, fake_ai, configure, work):
    await add_pdf(make_pdf(["", "two", "", "", "", "", "seven", ""]))

    await work(configure(fake_ai(), pages_per_batch=2))

    assert await state(pool) == ("ready", 8, 8, 0, None)
    assert await passage_pages(pool) == [2, 7]


async def test_nul_characters_end_to_end(pool, add_pdf, fake_ai, configure, work):
    # PyMuPDF turns this NUL into a space by itself, so _clean is covered in test_pdf.py
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "x")  # brings the font
        content = b"BT /helv 11 Tf 72 700 Td (net\\000sales) Tj ET"
        doc.update_stream(page.get_contents()[0], content)
        data = doc.tobytes()
    with pymupdf.open("pdf", data) as doc:
        assert "\0" in doc[0].get_text()
    await add_pdf(data)

    await work(configure(fake_ai()))

    assert (await state(pool))[0] == "ready"
    [(text,)] = await sql(pool, "SELECT text FROM passages")
    assert text.startswith("net") and text.endswith("sales")


def encrypted():
    with pymupdf.open() as doc:
        doc.new_page()
        return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret")


@pytest.mark.parametrize(
    ("make_data", "overrides", "error"),
    [
        (encrypted, {}, "This PDF is password-protected."),
        (lambda: make_pdf(["x"] * 301), {}, "This PDF has more than 300 pages."),
        (lambda: make_pdf([""] * 7), {}, "No text found. Scanned PDFs are not supported."),
        (lambda: make_pdf(["x"] * 7), {"max_passages": 6}, "This PDF has too much text."),
    ],
    ids=["password", "pages", "no text", "too much text"],
)
async def test_permanent_failures(
    pool, add_pdf, fake_ai, configure, work, make_data, overrides, error
):
    await add_pdf(make_data())

    await work(configure(fake_ai(), **overrides))

    status, *_, reason = await state(pool)
    assert (status, reason) == ("failed", error)
    assert await claim(pool, 60, 3) is None  # one attempt was enough
    assert len(await passage_pages(pool)) <= overrides.get("max_passages", 0)


@pytest.mark.parametrize(
    ("second_page", "max_passages", "expected"),
    [
        ("", 1000, ("ready", None)),  # the text was on a page saved before the restart
        ("two", 1, ("failed", "This PDF has too much text.")),
    ],
)
async def test_resuming_counts_the_saved_passages(
    pool, add_pdf, fake_ai, configure, work, second_page, max_passages, expected
):
    await add_pdf(make_pdf(["one", second_page]))
    await work(configure(fake_ai(), pages_per_batch=1))
    await sql(pool, "DELETE FROM passages WHERE page = 2")
    await sql(pool, "UPDATE documents SET status = 'queued', pages_done = 1")

    await work(configure(fake_ai(), pages_per_batch=1, max_passages=max_passages))

    status, _, _, _, error = await state(pool)
    assert (status, error) == expected
    assert await passage_pages(pool) == [1]


async def test_out_of_quota_waits_then_continues(pool, add_pdf, fake_ai, configure, work):
    await add_pdf(make_pdf([f"page {n}" for n in range(1, 13)]))

    await work(configure(fake_ai(fail_after=1)))

    assert await state(pool) == ("queued", 5, 12, 0, None)
    [(wait,)] = await sql(pool, "SELECT extract(epoch FROM run_after - now())::int FROM documents")
    assert 50 <= wait <= 60
    await sql(pool, "UPDATE documents SET run_after = now()")
    await work(configure(fake_ai()))
    assert await state(pool) == ("ready", 12, 12, 0, None)
    assert await passage_pages(pool) == list(range(1, 13))


async def test_no_claims_while_the_provider_is_away(
    pool, add_pdf, visitor, make_document, fake_ai, configure, running, monkeypatch, caplog
):
    caplog.set_level("INFO")
    monkeypatch.setattr(worker, "PROVIDER_RETRY_SECONDS", 1)
    monkeypatch.setattr(worker, "CLEAN_UP_SECONDS", 0)
    claimed = []

    async def spy(*args):
        lease = await claim(*args)
        if lease:
            claimed.append(lease.document_id)
        return lease

    monkeypatch.setattr(worker, "claim", spy)
    for text in ("one", "two"):
        await add_pdf(make_pdf([text]))
    settings = configure(fake_ai(fail_after=0))
    running(settings)
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'queued' AND run_after > now()")
    _, visitor_id = await visitor()
    await make_document(visitor_id, expired=True)

    await asyncio.sleep(2.5)  # both documents are due, and the provider was tried again

    assert len(claimed) == 1
    assert caplog.text.count("provider still away") >= 2
    assert not await sql(pool, "SELECT 1 FROM documents WHERE delete_after < now()")  # cleaned up

    settings.cloudflare_base_url = fake_ai()
    await wait_for(
        pool, "SELECT 1 FROM documents HAVING count(*) FILTER (WHERE status = 'ready') = 2"
    )
    assert len(claimed) == 3
    assert caplog.text.count("provider is back") == 1


async def test_other_errors_are_retried_and_counted(
    pool, add_pdf, configure, work, monkeypatch, caplog
):
    async def broken(texts, settings):
        raise RuntimeError(f"cannot embed {texts}")

    monkeypatch.setattr(worker, "embed", broken)
    await add_pdf(make_pdf(["private words"]))

    lease = await work(configure(""))

    assert await state(pool) == ("queued", 0, None, 1, None)
    assert await claim(pool, 60, 3) is None  # not at once
    assert f"{lease.document_id} postponed: RuntimeError" in caplog.text
    assert "private words" not in caplog.text


async def test_batch_committed_but_reported_as_failed(
    pool, add_pdf, fake_ai, configure, work, monkeypatch
):
    async def connection_lost_after_commit(*args):
        await queue.save_batch(*args)
        raise psycopg.OperationalError("connection lost")

    await add_pdf(make_pdf([f"page {n}" for n in range(1, 13)]))
    settings = configure(fake_ai())

    with monkeypatch.context() as patch:
        patch.setattr(worker, "save_batch", connection_lost_after_commit)
        await work(settings)

    assert (await state(pool))[:2] == ("queued", 5)
    await sql(pool, "UPDATE documents SET run_after = now()")
    await work(settings)
    assert await state(pool) == ("ready", 12, 12, 0, None)
    assert await passage_pages(pool) == list(range(1, 13))


async def test_lease_is_renewed_during_a_slow_embedding(
    pool, add_pdf, fake_ai, configure, work, monkeypatch, caplog
):
    renewals = []

    async def fails_first(*args):
        renewals.append(args)
        if len(renewals) == 1:
            raise psycopg.OperationalError("connection lost")
        await queue.renew(*args)

    monkeypatch.setattr(worker, "renew", fails_first)
    await add_pdf(make_pdf(["one"]))
    working = asyncio.create_task(work(configure(fake_ai(delay=2.5), lease_seconds=1)))
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'processing'")

    while not working.done():
        assert await claim(pool, 1, 3) is None
        await asyncio.sleep(0.05)

    await working
    assert await state(pool) == ("ready", 1, 1, 0, None)
    assert len(renewals) > 3
    assert "OperationalError" in caplog.text


async def test_lost_lease_stops_the_work_at_once(pool, add_pdf, fake_ai, configure, work):
    await add_pdf(make_pdf(["one"]))
    working = asyncio.create_task(work(configure(fake_ai(delay=60), lease_seconds=1)))
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'processing'")

    await sql(pool, "UPDATE documents SET lease_token = gen_random_uuid()")

    await asyncio.wait_for(working, 5)
    assert (await state(pool))[0] == "processing"  # the new owner's document is left alone


async def test_deleted_while_processing(pool, add_pdf, fake_ai, configure, running):
    deleted = await add_pdf(make_pdf(["a"] * 40))
    running(configure(fake_ai(delay=0.3)))
    await wait_for(pool, "SELECT 1 FROM documents WHERE pages_done > 0")
    following = await add_pdf(make_pdf(["b"]))

    await sql(pool, "DELETE FROM documents WHERE id = %s", deleted)

    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")
    assert await sql(pool, "SELECT document_id, text FROM passages") == [(following, "b")]


async def test_stops_although_the_document_was_deleted(pool, add_pdf, fake_ai, configure, running):
    await add_pdf(make_pdf(["one"]))
    task = running(configure(fake_ai(delay=60)))
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'processing'")
    await sql(pool, "DELETE FROM documents")

    task.cancel()  # what SIGTERM does

    await asyncio.wait_for(task, 5)


@pytest.mark.parametrize("claim_fails", [False, True])
async def test_stops_during_a_claim(
    pool, add_pdf, configure, running, monkeypatch, caplog, claim_fails
):
    committed, release = asyncio.Event(), asyncio.Event()

    async def held(*args):
        lease = await claim(*args)
        committed.set()
        await release.wait()
        if claim_fails:
            raise psycopg.OperationalError("connection lost")
        return lease

    monkeypatch.setattr(worker, "claim", held)
    await add_pdf(make_pdf(["one"]))
    task = running(configure(""))
    await asyncio.wait_for(committed.wait(), 20)

    task.cancel()  # what SIGTERM does
    await asyncio.sleep(0)
    release.set()

    await asyncio.wait_for(task, 5)
    if claim_fails:  # nobody knows the lease, so it has to run out
        assert "OperationalError" in caplog.text
    else:
        assert await state(pool) == ("queued", 0, None, 0, None)
        assert await claim(pool, 60, 3)


async def test_database_errors_do_not_end_the_loop(
    pool, add_pdf, fake_ai, configure, running, monkeypatch, caplog
):
    def failing_once(real):
        calls = []

        async def call(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise psycopg.OperationalError("the database is asleep")
            return await real(*args, **kwargs)

        return call

    async def no_quota(texts, settings):
        raise ProviderUnavailable("Cloudflare answered 429")

    for name in ("clean_up", "claim", "retry_later"):
        monkeypatch.setattr(worker, name, failing_once(getattr(queue, name)))
    monkeypatch.setattr(worker, "embed", no_quota)
    await add_pdf(make_pdf(["one"]))

    # the first retry_later fails, so the lease has to run out before the second one
    running(configure("", lease_seconds=1))

    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'queued' AND run_after > now()")
    assert caplog.text.count("OperationalError") == 3


async def last_query(pool):
    """When the worker last began or ended something in this test's database."""
    query = (
        "SELECT max(state_change) FROM pg_stat_activity"
        " WHERE datname = current_database() AND application_name = 'worker'"
    )
    return (await sql(pool, query))[0][0]


@pytest.fixture
def claimed(monkeypatch):
    """`await claimed(n)` waits until the worker has asked for work n times. `claimed.count`."""

    async def wait(number):
        async with asyncio.timeout(20):
            while wait.count < number:
                await asyncio.sleep(0.02)

    async def spy(*args):
        wait.count += 1
        return await claim(*args)

    wait.count = 0
    monkeypatch.setattr(worker, "claim", spy)
    return wait


async def test_an_idle_worker_leaves_the_database_alone(
    pool, configure, running, monkeypatch, claimed
):
    monkeypatch.setattr(worker, "BUSY_SECONDS", 1)
    monkeypatch.setattr(worker, "CLEAN_UP_SECONDS", 0)
    running(configure("", idle_poll_seconds=600))
    await claimed(3)  # it is still busy
    await asyncio.sleep(1.5)

    before = await last_query(pool)
    await asyncio.sleep(5)

    assert before and await last_query(pool) == before


async def test_an_upload_wakes_an_idle_worker(
    pool, add_pdf, fake_ai, configure, running, monkeypatch, claimed
):
    monkeypatch.setattr(worker, "BUSY_SECONDS", 0.2)
    queue.wake()  # an earlier upload
    running(configure(fake_ai(), idle_poll_seconds=600))
    await claimed(1)
    await asyncio.sleep(1)
    await add_pdf(make_pdf(["one"]))
    await asyncio.sleep(1.5)
    assert (await state(pool))[0] == "queued"  # it really was idle

    queue.wake()

    async with asyncio.timeout(3):
        await wait_for(pool, "SELECT 1 FROM documents WHERE status <> 'queued'")
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")


async def test_a_retry_after_an_error_does_not_wait_for_the_slow_poll(
    pool, add_pdf, fake_ai, configure, running, monkeypatch
):
    calls = []

    async def fails_once(texts, settings):
        calls.append(time.monotonic())
        if len(calls) == 1:
            await asyncio.sleep(2)  # so that nothing but this document keeps the worker busy
            raise RuntimeError("no")
        return await embed(texts, settings)

    monkeypatch.setattr(worker, "embed", fails_once)
    monkeypatch.setattr(worker, "BUSY_SECONDS", 7)
    await add_pdf(make_pdf(["one"]))
    running(configure(fake_ai(), idle_poll_seconds=600))

    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")

    assert calls[1] - calls[0] < 2 + 10


async def test_a_lease_that_the_database_lost_is_waited_for(
    pool, add_pdf, fake_ai, configure, running, monkeypatch
):
    """After an error nobody knows whether the document is still held, so it counts as held."""
    calls = []

    async def committed_but_reported_as_failed(*args):
        lease = await claim(*args)
        calls.append(lease)
        if len(calls) == 1:
            await asyncio.sleep(1.5)
            raise psycopg.OperationalError("connection lost")
        return lease

    monkeypatch.setattr(worker, "claim", committed_but_reported_as_failed)
    monkeypatch.setattr(worker, "BUSY_SECONDS", 1.5)
    await add_pdf(make_pdf(["one"]))
    running(configure(fake_ai(), idle_poll_seconds=600, lease_seconds=2))

    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")


async def test_the_provider_is_tried_again_every_minute(
    pool, add_pdf, fake_ai, configure, running, monkeypatch, claimed
):
    assert worker.PROVIDER_RETRY_SECONDS == 60
    assert worker.BUSY_SECONDS == 90 > configure("").lease_seconds
    monkeypatch.setattr(worker, "PROVIDER_RETRY_SECONDS", 1)
    monkeypatch.setattr(worker, "BUSY_SECONDS", 0)
    tries = []

    async def spy_embed(texts, settings):
        tries.append(texts)
        return await embed(texts, settings)

    monkeypatch.setattr(worker, "embed", spy_embed)
    await add_pdf(make_pdf(["one"]))
    settings = configure(fake_ai(fail_after=0), idle_poll_seconds=600)
    running(settings)
    await wait_for(pool, "SELECT 1 FROM documents WHERE run_after > created_at")
    await asyncio.sleep(0.2)
    before = await last_query(pool)

    await asyncio.sleep(3.5)

    assert claimed.count == 1
    assert tries.count(["hello"]) >= 2
    assert await last_query(pool) == before  # each claim would download the whole file

    settings.cloudflare_base_url = fake_ai()
    await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")  # by itself


async def test_a_document_of_another_worker_is_not_left_for_the_slow_poll(
    pool, add_pdf, fake_ai, configure, running, monkeypatch, claimed
):
    monkeypatch.setattr(worker, "BUSY_SECONDS", 0.5)
    await add_pdf(make_pdf(["one"]))
    lease = await claim(pool, 60, 3)  # by the worker of the old deployment
    running(configure(fake_ai(), idle_poll_seconds=600))
    await claimed(1)
    await asyncio.sleep(1.5)

    # it stops, and its wake file is on another disk
    await queue.retry_later(pool, lease, 1, count_attempt=False)

    async with asyncio.timeout(6):
        await wait_for(pool, "SELECT 1 FROM documents WHERE status = 'ready'")


async def test_a_document_that_keeps_failing_is_downloaded_ever_less_often(
    pool, add_pdf, configure, running, monkeypatch
):
    """The test call succeeds each time, and each claim downloads the whole file."""
    assert worker.MAX_PROVIDER_RETRY_SECONDS == 900
    monkeypatch.setattr(worker, "PROVIDER_RETRY_SECONDS", 0.1)
    monkeypatch.setattr(worker, "MAX_PROVIDER_RETRY_SECONDS", 0.4)
    waits, good_batches = [], 0

    async def refuse(texts, settings):
        nonlocal good_batches
        if texts != ["hello"]:
            if not good_batches:
                raise ProviderUnavailable("Cloudflare answered 429")
            good_batches -= 1
        return [vector(text) for text in texts]

    async def spy(pool, lease, seconds, count_attempt):
        nonlocal good_batches
        waits.append(seconds)
        good_batches = int(len(waits) == 4)
        await queue.retry_later(pool, lease, seconds, count_attempt)

    monkeypatch.setattr(worker, "embed", refuse)
    monkeypatch.setattr(worker, "retry_later", spy)
    await add_pdf(make_pdf(["one", "two"]))
    running(configure("", pages_per_batch=1))

    async with asyncio.timeout(20):
        while len(waits) < 6:
            await asyncio.sleep(0.02)

    assert waits[:6] == [0.1, 0.2, 0.4, 0.4, 0.1, 0.2]  # the fifth time one page got through
