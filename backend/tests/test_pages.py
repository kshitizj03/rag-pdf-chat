import asyncio
import json
import os
import signal
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pymupdf
import pytest
import uvicorn

from app.passages import split_page
from tests.pdfs import ink, make_hanging_pdf, make_page, make_pdf
from tests.test_documents import count

PDF = make_pdf(["one", "two", "three"])


@pytest.fixture(scope="module")
def shared_child():
    """Starting a child takes seconds, so the tests that leave it alone use this one."""
    from app.pdf import PdfReader

    reader = PdfReader(timeout_seconds=20)
    yield reader
    reader.close()


@pytest.fixture
async def client(make_client, shared_child):
    client = await make_client()
    pages = client._transport.app.state.pages
    own, pages._reader = pages._reader, shared_child
    yield client
    pages._reader = own  # so that closing the app leaves the shared child running


@pytest.fixture
def store(make_document, pool, shared_child, tmp_path):
    """`await store(visitor_id)` is a document with its file, and returns its id.

    `read=True` adds its passages, as the worker makes them. `passages` are texts for page 1.
    """

    async def make(visitor_id=None, data=PDF, read=False, passages=(), **kwargs):
        document_id = await make_document(visitor_id, **kwargs)
        rows = [(1, position, text) for position, text in enumerate(passages)]
        if read:
            path = tmp_path / "read.pdf"
            path.write_bytes(data)
            texts = shared_child.read_pages(path, 0, shared_child.page_count(path))
            for page, text in enumerate(texts, 1):
                rows += [(page, p.position, p.text) for p in split_page(text, page, "a.pdf")]
        async with pool.connection() as conn:
            await conn.execute("INSERT INTO document_files VALUES (%s, %s)", [document_id, data])
            await conn.cursor().executemany(
                "INSERT INTO passages (document_id, page, position, header, text, embedding)"
                " VALUES (%s, %s, %s, '', %s, array_fill(0, ARRAY[384])::vector)",
                [(document_id, *row) for row in rows],
            )
        return document_id

    return make


@pytest.fixture
def file_reads(monkeypatch):
    """Collects one item for every time a document's file is read from the database."""
    reads = []
    execute = psycopg.AsyncConnection.execute

    async def spy(self, query, *args, **kwargs):
        if str(query).startswith("SELECT content"):
            reads.append(query)
        return await execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.AsyncConnection, "execute", spy)
    return reads


def url(document_id, page=1):
    return f"/api/documents/{document_id}/pages/{page}.png"


def pages_of(client):
    return client._transport.app.state.pages


async def test_page_image(client, visitor, store):
    headers, me = await visitor()
    document_id = await store(me)

    response = await client.get(url(document_id), headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")
    assert response.headers["cache-control"] == "private, max-age=86400"
    assert "Authorization" in response.headers["vary"].split(", ")


async def test_token_is_required(client, store):
    response = await client.get(url(await store()))

    assert response.status_code == 401


@pytest.mark.parametrize("status", ["queued", "processing", "failed"])
async def test_document_can_be_viewed_before_it_is_ready(client, visitor, store, status):
    headers, me = await visitor()

    response = await client.get(url(await store(me, status=status)), headers=headers)

    assert response.status_code == 200


@pytest.mark.parametrize("kind", ["theirs", "unknown", "expired", "not stored"])
async def test_document_that_is_not_there(client, visitor, store, make_document, kind):
    headers, me = await visitor()
    _, other = await visitor()
    if kind == "theirs":
        document_id = await store(other)
    elif kind == "expired":
        document_id = await store(me, expired=True)
    elif kind == "not stored":
        document_id = await make_document(me)
    else:
        document_id = uuid4()

    response = await client.get(url(document_id), headers=headers)

    assert response.status_code == 404
    assert set(response.json()) == {"detail", "request_id"}


@pytest.mark.parametrize("page", [0, -1, 4, 9999])
async def test_page_that_is_not_there(client, visitor, store, page):
    headers, me = await visitor()

    response = await client.get(url(await store(me), page), headers=headers)

    assert response.status_code == 404


async def test_cached_file_does_not_outlive_the_right_to_see_it(client, visitor, store, pool):
    mine, me = await visitor()
    theirs, _ = await visitor()
    document_id = await store(me)
    assert (await client.get(url(document_id), headers=mine)).status_code == 200

    assert (await client.get(url(document_id), headers=theirs)).status_code == 404
    async with pool.connection() as conn:
        await conn.execute("UPDATE documents SET delete_after = now()")
    assert (await client.get(url(document_id), headers=mine)).status_code == 404


async def test_file_is_read_once(client, visitor, store, file_reads):
    headers, me = await visitor()
    document_id = await store(me)

    for page in (1, 2, 3):
        assert (await client.get(url(document_id, page), headers=headers)).status_code == 200

    assert len(file_reads) == 1


async def test_twenty_requests_at_once(client, visitor, store, file_reads):
    headers, me = await visitor()
    document_id = await store(me)

    responses = await asyncio.gather(
        *[client.get(url(document_id, 1 + n % 3), headers=headers) for n in range(20)]
    )

    assert [r.status_code for r in responses] == [200] * 20
    assert len(file_reads) == 1


async def test_twenty_requests_for_more_documents_than_are_kept(client, visitor, store):
    headers, me = await visitor()
    documents = [await store(me) for _ in range(7)]

    responses = await asyncio.gather(
        *[client.get(url(documents[n % 7]), headers=headers) for n in range(20)]
    )

    assert [r.status_code for r in responses] == [200] * 20


async def test_five_files_are_kept_where_only_the_app_can_read(client, visitor, store, monkeypatch):
    from app import pages

    monkeypatch.setattr(pages, "MAX_FILES", 5)
    headers, me = await visitor()
    documents = [await store(me) for _ in range(7)]
    for document_id in documents[:5] + [documents[0]] + documents[5:]:
        assert (await client.get(url(document_id), headers=headers)).status_code == 200

    folder = pages_of(client)._folder

    assert folder.stat().st_mode & 0o777 == 0o700
    # the first was used again, so the second and third have left
    kept = [documents[n] for n in (0, 3, 4, 5, 6)]
    assert sorted(p.name for p in folder.iterdir()) == sorted(f"{d}.pdf" for d in kept)


async def test_deleting_a_document_removes_its_file(client, visitor, store):
    headers, me = await visitor()
    document_id = await store(me)
    await client.get(url(document_id), headers=headers)

    response = await client.delete(f"/api/documents/{document_id}", headers=headers)

    assert response.status_code == 204
    assert list(pages_of(client)._folder.iterdir()) == []
    assert (await client.get(url(document_id), headers=headers)).status_code == 404


async def test_no_connection_is_held_while_waiting_for_the_reader(client, visitor, store):
    headers, me = await visitor()
    image, words = await store(me), await store(me, read=True)
    body = {"passage": 0, "pieces": ["one"]}
    pool = client._transport.app.state.pool

    async with pages_of(client)._turn:  # the reader is busy
        requests = [
            asyncio.create_task(client.get(url(image), headers=headers)),
            asyncio.create_task(
                client.post(f"/api/documents/{words}/pages/1/boxes", headers=headers, json=body)
            ),
        ]
        await asyncio.sleep(1)
        stats = pool.get_stats()
        assert not any(request.done() for request in requests)
        assert stats["pool_size"] == stats["pool_available"]

    assert [(await request).status_code for request in requests] == [200, 200]


async def test_hung_reader(make_client, visitor, store):
    client = await make_client(pdf_timeout_seconds=2)
    headers, me = await visitor()
    first, second = await store(me), await store(me)
    assert (await client.get(url(first), headers=headers)).status_code == 200
    # alive but never answers, like a file that hangs the parser
    os.kill(pages_of(client)._reader._process.pid, signal.SIGSTOP)

    response = await asyncio.wait_for(client.get(url(first), headers=headers), 10)

    assert response.status_code == 503
    assert response.json()["detail"] == "This page can't be shown right now."
    assert (await client.get(url(second), headers=headers)).status_code == 200


async def test_unreadable_file(client, visitor, store):
    headers, me = await visitor()

    response = await client.get(url(await store(me, data=b"%PDF-1.7 junk")), headers=headers)

    assert response.status_code == 503
    assert response.json()["detail"] == "This page can't be shown right now."


@asynccontextmanager
async def real_server(settings):
    """Only a real server shows what happens when a client hangs up."""
    from app.main import create_app

    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_config=None))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        yield app, server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await serving


async def send(port, headers, path, body=""):
    """A GET, or a POST of `body`."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lines = [f"{'POST' if body else 'GET'} {path} HTTP/1.1", "Host: test", "Connection: close"]
    lines += [f"{name}: {value}" for name, value in headers.items()]
    if body:
        lines += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
    writer.write(("\r\n".join(lines) + "\r\n\r\n" + body).encode())
    await writer.drain()
    return reader, writer


async def status(port, headers, path) -> int:
    reader, writer = await send(port, headers, path)
    answer = await reader.read()
    writer.close()
    return int(answer.split()[1])


@pytest.mark.parametrize(
    "path,body",
    [("1.png", ""), ("1/boxes", '{"passage": 0, "pieces": ["one"]}')],
    ids=["image", "boxes"],
)
async def test_client_that_left_is_not_served(
    settings, visitor, store, file_reads, shared_child, path, body
):
    headers, me = await visitor()
    document_id = await store(me, read=True)
    async with real_server(settings) as (app, port):
        own, app.state.pages._reader = app.state.pages._reader, shared_child
        async with app.state.pages._turn:  # the reader is busy
            path = f"/api/documents/{document_id}/pages/{path}"
            sent = [await send(port, headers, path, body) for _ in range(3)]
            await asyncio.sleep(0.5)
            for _, writer in sent:
                writer.close()
            await asyncio.sleep(0.5)
        await asyncio.sleep(0.5)

        assert file_reads == []
        assert await status(port, headers, url(document_id)) == 200
        app.state.pages._reader = own


async def test_hanging_document_does_not_hold_up_others(settings, visitor, store):
    mine, me = await visitor()
    theirs, other = await visitor()
    good, bad = await store(other), await store(me, data=make_hanging_pdf())
    async with real_server(settings.model_copy(update={"pdf_timeout_seconds": 3})) as (_, port):
        assert await status(port, theirs, url(good)) == 200  # the child is running
        sent = [await send(port, mine, url(bad)) for _ in range(8)]
        await asyncio.sleep(0.5)
        for _, writer in sent:
            writer.close()

        started = time.monotonic()
        assert await status(port, theirs, url(good, 2)) == 200
        assert time.monotonic() - started < 8


async def test_failed_document_is_not_tried_again_for_a_while(client, visitor, store, monkeypatch):
    from app import pages

    now = 0
    monkeypatch.setattr(pages, "time", SimpleNamespace(monotonic=lambda: now))
    headers, me = await visitor()
    bad, good = await store(me, data=b"%PDF-1.7 junk"), await store(me)
    reader, calls = pages_of(client)._reader, []
    page_png = reader.page_png
    monkeypatch.setattr(reader, "page_png", lambda *a: calls.append(a) or page_png(*a))

    for page in (1, 1, 2):
        assert (await client.get(url(bad, page), headers=headers)).status_code == 503
    assert len(calls) == 1
    assert (await client.get(url(good), headers=headers)).status_code == 200

    now = pages.FAILED_SECONDS + 1
    assert (await client.get(url(bad), headers=headers)).status_code == 503
    assert len(calls) == 3


async def test_only_so_many_failures_are_remembered(client, visitor, store, monkeypatch):
    from app import pages
    from app.pdf import BadPdf

    def unreadable(path, page):
        raise BadPdf("unreadable")

    monkeypatch.setattr(pages, "MAX_FAILED", 2)
    monkeypatch.setattr(pages_of(client)._reader, "page_png", unreadable)
    headers, me = await visitor()
    for _ in range(3):
        bad = await store(me)
        assert (await client.get(url(bad), headers=headers)).status_code == 503

    assert len(pages_of(client)._failed) == 2


async def test_wait_for_the_reader_is_limited(make_client, visitor, store):
    client = await make_client(pdf_timeout_seconds=1)
    headers, me = await visitor()
    document_id = await store(me)

    async with pages_of(client)._turn:
        response = await asyncio.wait_for(client.get(url(document_id), headers=headers), 5)

    assert response.status_code == 503
    assert (await client.get(url(document_id), headers=headers)).status_code == 200


async def test_one_visitor_cannot_fill_the_queue(client, visitor, store, monkeypatch):
    from app import pages

    monkeypatch.setattr(pages, "MAX_WAITING", 2)
    mine, me = await visitor()
    theirs, other = await visitor()
    documents = [await store(me), await store(me), await store(me)]
    last = await store(other)

    async with pages_of(client)._turn:
        waiting = [asyncio.create_task(client.get(url(d), headers=mine)) for d in documents[:2]]
        await asyncio.sleep(0.5)
        refused = await asyncio.wait_for(client.get(url(documents[2]), headers=mine), 5)
        others = asyncio.create_task(client.get(url(last), headers=theirs))
        await asyncio.sleep(0.5)
        assert not others.done()

    assert refused.status_code == 503
    assert [(await r).status_code for r in [*waiting, others]] == [200, 200, 200]
    assert (await client.get(url(documents[2]), headers=mine)).status_code == 200


async def test_file_is_removed_after_a_while(client, visitor, store, monkeypatch, file_reads):
    from app import pages

    monkeypatch.setattr(pages, "FILE_SECONDS", 1)
    headers, me = await visitor()
    document_id = await store(me)
    assert (await client.get(url(document_id), headers=headers)).status_code == 200

    await asyncio.sleep(1.5)

    assert list(pages_of(client)._folder.iterdir()) == []
    assert (await client.get(url(document_id), headers=headers)).status_code == 200
    assert len(file_reads) == 2


async def test_cached_files_stay_while_the_document_does(
    client, visitor, store, monkeypatch, file_reads
):
    headers, me = await visitor()
    document_id = await store(me)
    assert (await client.get(url(document_id), headers=headers)).status_code == 200

    loop = asyncio.get_running_loop()
    now = loop.time
    monkeypatch.setattr(loop, "time", lambda: now() + 11 * 60)
    await asyncio.sleep(0.1)  # a timer that is due by now runs

    assert (await client.get(url(document_id, 2), headers=headers)).status_code == 200
    assert len(file_reads) == 1
    await client.delete(f"/api/documents/{document_id}", headers=headers)
    assert list(pages_of(client)._folder.iterdir()) == []


@pytest.mark.parametrize(
    "setting,word",
    [("pages_per_visitor", "You have"), ("pages_per_ip", "network"), ("pages_per_day", "demo")],
)
async def test_page_images_have_a_daily_limit(
    client, visitor, store, pool, file_reads, setting, word
):
    setattr(client._transport.app.state.settings, setting, 2)
    headers, me = await visitor()
    document_id = await store(me, passages=["one"])
    other = await store(me)
    missing = await client.get(url(uuid4()), headers=headers)  # not counted: nothing is drawn
    drawn = [await client.get(url(document_id), headers=headers) for _ in range(2)]

    refused = await client.get(url(other), headers=headers)

    assert [r.status_code for r in [missing, *drawn, refused]] == [404, 200, 200, 429]
    assert word in refused.json()["detail"]
    assert len(file_reads) == 1  # refused before any work on the page
    assert await boxes(client, headers, document_id, "one")  # not counted, and still given
    assert await count(pool, "usage_events WHERE kind = 'page'") == 2


async def test_cached_file_does_not_outlive_its_document(client, visitor, store, pool):
    headers, me = await visitor()
    shared, mine = await store(), await store(me)
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE documents SET delete_after = now() + interval '3 seconds' WHERE id = %s", [mine]
        )
    for document_id in (shared, mine):
        assert (await client.get(url(document_id), headers=headers)).status_code == 200

    await asyncio.sleep(3.5)

    assert [p.name for p in pages_of(client)._folder.iterdir()] == [f"{shared}.pdf"]


async def test_a_document_that_is_left_alone_costs_no_page(
    client, visitor, store, pool, monkeypatch
):
    from app.pdf import PdfTimeout

    def page_png(path, page):
        raise PdfTimeout

    monkeypatch.setattr(pages_of(client)._reader, "page_png", page_png)
    headers, me = await visitor()
    document_id = await store(me)

    responses = [await client.get(url(document_id), headers=headers) for _ in range(3)]

    assert [r.status_code for r in responses] == [503] * 3
    assert await count(pool, "usage_events WHERE kind = 'page'") == 1  # only the one that was tried


async def test_file_deleted_while_it_is_fetched(client, visitor, store, monkeypatch):
    headers, me = await visitor()
    document_id = await store(me)
    execute = psycopg.AsyncConnection.execute

    async def delete_after_reading(self, query, *args, **kwargs):
        cursor = await execute(self, query, *args, **kwargs)
        if str(query).startswith("SELECT content"):
            response = await client.delete(f"/api/documents/{document_id}", headers=headers)
            assert response.status_code == 204
        return cursor

    monkeypatch.setattr(psycopg.AsyncConnection, "execute", delete_after_reading)
    await client.get(url(document_id), headers=headers)

    assert list(pages_of(client)._folder.iterdir()) == []


async def test_cancelled_request_keeps_its_turn_until_the_reader_is_done(
    client, visitor, store, pool, monkeypatch
):
    _, me = await visitor()
    document_id = await store(me)
    pages = pages_of(client)
    started, finish = threading.Event(), threading.Event()

    def slow(path, page):
        started.set()
        finish.wait(10)
        return path.read_bytes()

    monkeypatch.setattr(pages._reader, "page_png", slow)
    request = asyncio.create_task(pages.read(pool, me, document_id, "page_png", 1, lambda: False))
    await asyncio.to_thread(started.wait, 10)
    request.cancel()
    await asyncio.sleep(0.2)
    assert pages._turn.locked()

    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert not pages._turn.locked()


async def test_close_repeats_the_kill_without_blocking(client, visitor, store, pool, monkeypatch):
    _, me = await visitor()
    document_id = await store(me)
    pages = pages_of(client)
    started, killed = threading.Event(), threading.Event()
    kills = []

    def kill():
        kills.append(1)
        if len(kills) == 3:  # the first ones miss, like a child that is only just starting
            killed.set()

    def slow(path, page):
        started.set()
        killed.wait(10)
        return b""

    monkeypatch.setattr(pages._reader, "page_png", slow)
    monkeypatch.setattr(pages._reader, "kill", kill)
    request = asyncio.create_task(pages.read(pool, me, document_id, "page_png", 1, lambda: False))
    await asyncio.to_thread(started.wait, 10)

    await asyncio.wait_for(pages.close(), 5)

    assert len(kills) == 3
    assert not pages._folder.exists()
    await request


async def boxes(client, headers, document_id, *pieces, page=1, passage=0):
    response = await client.post(
        f"/api/documents/{document_id}/pages/{page}/boxes",
        headers=headers,
        json={"passage": passage, "pieces": list(pieces)},
    )
    assert response.status_code == 200, response.text
    return response.json()["boxes"]


def around(text, x, y):
    """The box of a text written at (x, y) on a 595 by 842 page, to within 1% of the page."""
    right = x + pymupdf.get_text_length(text)
    expected = [x / 595, (y - 11) / 842, right / 595, (y + 3) / 842]
    return pytest.approx(expected, abs=0.01)


# two tables with a "Total Company" row each
TABLES = [
    (x, y, cell)
    for y, row in [
        (100, ("Segment", "2021", "2020")),
        (120, ("Total Company", "1,577", "1,420")),
        (140, ("Health Care", "88", "77")),
        (300, ("Region", "2021", "2020")),
        (320, ("Total Company", "310", "295")),
    ]
    for x, cell in zip((72, 250, 350), row, strict=True)
]


def row_box(y):
    right = 350 + pymupdf.get_text_length("295")
    return pytest.approx([72 / 595, (y - 11) / 842, right / 595, (y + 3) / 842], abs=0.01)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
async def test_boxes_are_where_the_words_are(client, visitor, store, rotation):
    headers, me = await visitor()
    data = make_page([(72, 100, "Capital expenditure"), (300, 500, "was 1,577.")], rotation)
    document_id = await store(me, data=data, read=True)

    [box] = await boxes(client, headers, document_id, "Capital expenditure")
    assert box == around("Capital expenditure", 72, 100)
    [box] = await boxes(client, headers, document_id, "Capital")
    assert box == around("Capital", 72, 100)
    [box] = await boxes(client, headers, document_id, "1,577")
    before = 300 + pymupdf.get_text_length("was ")
    assert box == around("1,577.", before, 500)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
async def test_boxes_on_a_cropped_page_cover_the_ink(client, visitor, store, rotation):
    headers, me = await visitor()
    with pymupdf.open(stream=make_page([(200, 300, "Revenue")], rotation)) as doc:
        doc[0].set_cropbox(doc[0].mediabox + (40, 60, -90, -30))
        document_id = await store(me, data=doc.tobytes(), read=True)

    [[x0, y0, x1, y1]] = await boxes(client, headers, document_id, "Revenue")
    left, right, top, bottom = ink((await client.get(url(document_id), headers=headers)).content)
    assert [x0, x1] == pytest.approx([left, right], abs=0.01)
    assert y0 - 0.005 <= top and bottom <= y1 + 0.005


async def test_pieces_that_stand_together_win(client, visitor, store):
    headers, me = await visitor()
    document_id = await store(me, data=make_page(TABLES), read=True)

    # the first "Total Company" is several lines from "310"
    label, figure = await boxes(client, headers, document_id, "Total Company", "310")
    assert label == around("Total Company", 72, 320)
    assert figure == around("310", 250, 320)
    [row] = await boxes(client, headers, document_id, "Total Company 310 295")
    assert row == row_box(320)


async def test_pieces_too_far_apart_for_the_checker_are_not_highlighted(client, visitor, store):
    headers, me = await visitor()
    document_id = await store(me, data=make_page(TABLES), read=True)

    assert await boxes(client, headers, document_id, "Segment", "310") == []


ROW = "Net income 310"
# more than one passage holds
LONG_PAGE = make_page(
    [
        (72, 60, ROW),
        *[(72, 80 + 15 * n, f"{n} words that fill one line of this long page") for n in range(46)],
        (72, 790, ROW),
    ]
)


@pytest.mark.parametrize("passage,y", [(0, 60), (1, 790)])
async def test_the_row_of_the_quoted_passage_is_highlighted(client, visitor, store, passage, y):
    headers, me = await visitor()
    document_id = await store(me, data=LONG_PAGE, read=True)

    found = await boxes(client, headers, document_id, "Net income", "310", passage=passage)

    left = 72 + pymupdf.get_text_length("Net income ")
    assert found == [around("Net income", 72, y), around("310", left, y)]


async def test_of_two_rows_in_one_passage_the_checkers_is_highlighted(client, visitor, store):
    headers, me = await visitor()
    data = make_page([(72, 100, ROW), (72, 120, "Other income 5"), (72, 140, ROW)])
    document_id = await store(me, data=data, read=True)

    assert await boxes(client, headers, document_id, ROW) == [around(ROW, 72, 100)]


@pytest.mark.parametrize("place", ["document", "page", "visitor", "nowhere"])
async def test_passage_from_elsewhere_is_refused(client, visitor, store, place):
    headers, me = await visitor()
    _, other = await visitor()
    # the page asked for has passage 0 only
    document_id = await store(me, data=make_pdf([ROW, "two"]), passages=[ROW])
    asked, page, passage = document_id, 1, 1
    if place == "document":
        await store(me, passages=[ROW, "secret"])
    elif place == "page":
        page, passage = 2, 0
    elif place == "visitor":
        asked, passage = await store(other, passages=[ROW, "secret"]), 1
    else:
        passage = 10**30

    response = await client.post(
        f"/api/documents/{asked}/pages/{page}/boxes",
        headers=headers,
        json={"passage": passage, "pieces": [ROW]},
    )

    assert response.status_code == 404
    assert set(response.json()) == {"detail", "request_id"}


async def test_row_that_the_page_reads_in_another_order(client, visitor, store, pool):
    from app.citations import locate

    headers, me = await visitor()
    quote = "Net income (a) 310 290"
    # with these sizes and heights the words come as "Net income 310 (a) 290", unlike the passage
    row = [("Net income", 7, 100), ("(a)", 11, 105), ("310", 7, 100), ("290", 7, 105)]
    with pymupdf.open(stream=make_page([(72, 790, quote)])) as doc:
        for n, (text, size, y) in enumerate(row):
            doc[0].insert_text((72 + 70 * n, y), text, fontsize=size)
        for n in range(46):
            line = f"{n} words that fill one line of this long page and so on"
            doc[0].insert_text((72, 150 + 13 * n), line)
        document_id = await store(me, data=doc.tobytes(), read=True)
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT text FROM passages WHERE position = 0")
        (passage,) = await cursor.fetchone()
    assert locate([quote], passage)

    # the same row at the bottom isn't the one that was quoted
    assert await boxes(client, headers, document_id, quote) == []


@pytest.mark.parametrize("passage", ["Otherwise read: Net income 310", ROW])
async def test_passage_without_one_certain_place(client, visitor, store, passage):
    headers, me = await visitor()
    data = make_page([(72, 100, ROW), (72, 120, "Other income 5"), (72, 140, ROW)])
    document_id = await store(me, data=data, passages=[passage])

    assert await boxes(client, headers, document_id, ROW) == []
    assert await boxes(client, headers, document_id, "Other income 5") == []


def test_passage_with_other_spaces_than_the_page():
    from app.pages import _boxes

    long = "x" * 150
    [passage] = split_page(f"Seelong {long} 310", 1, "a.pdf")
    assert f"Seelong {long[:100]} {long[100:]} 310" == passage.text
    words = [(n / 4, 0.1, n / 4 + 0.2, 0.2, w) for n, w in enumerate(["See", "long", long, "310"])]

    assert _boxes(words, passage.text, ["Seelong"]) == [[0, 0.1, 0.45, 0.2]]
    assert _boxes(words, passage.text, [long[:100], "310"]) == [
        [0.5, 0.1, 0.7, 0.2],
        [0.75, 0.1, 0.95, 0.2],
    ]


async def test_quote_over_two_lines(client, visitor, store):
    headers, me = await visitor()
    lines = [(72, 100, "Net sales rose because"), (72, 116, "of higher prices.")]
    document_id = await store(me, data=make_page(lines), read=True)

    first, second = await boxes(client, headers, document_id, "rose because of higher")

    assert first == around("rose because", 72 + pymupdf.get_text_length("Net sales "), 100)
    assert second == around("of higher", 72, 116)


async def test_words_cut_by_the_edge_of_the_page(client, visitor, store):
    headers, me = await visitor()
    document_id = await store(
        me, data=make_page([(-3, 6, "Revenue"), (570, 845, "Total")]), read=True
    )

    found = await boxes(client, headers, document_id, "Revenue")
    found += await boxes(client, headers, document_id, "Total")

    assert len(found) == 2
    assert all(0 <= value <= 1 for box in found for value in box)


@pytest.mark.parametrize("piece", ["Operating income", "Total Company 999", "1,5771,420", "..."])
async def test_words_that_are_not_there(client, visitor, store, piece):
    headers, me = await visitor()
    document_id = await store(me, data=make_page(TABLES), read=True)

    assert await boxes(client, headers, document_id, piece) == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"passage": 0, "pieces": []},
        {"passage": 0, "pieces": "secret words"},
        {"passage": 0, "pieces": [7]},
        {"passage": 0, "pieces": ["secret words"] * 11},
        {"passage": 0, "pieces": ["secret words", "x" * 589]},
        {"pieces": ["secret words"]},
        {"passage": "secret", "pieces": ["one"]},
    ],
    ids=[
        *["nothing", "none", "text", "number", "too many", "too long"],
        *["no passage", "bad passage"],
    ],
)
async def test_bad_quotes_are_refused_and_not_repeated(client, visitor, store, caplog, body):
    headers, me = await visitor()
    path = f"/api/documents/{await store(me)}/pages/1/boxes"

    response = await client.post(path, headers=headers, json=body)

    assert response.status_code == 422
    assert response.json()["detail"] == "The request is not valid."
    assert "secret" not in response.text + caplog.text


async def test_longest_quote_is_taken(client, visitor, store):
    headers, me = await visitor()

    assert await boxes(client, headers, await store(me, read=True), *["x" * 60] * 10) == []


async def test_boxes_only_for_what_the_visitor_can_see(client, visitor, store):
    headers, me = await visitor()
    theirs, _ = await visitor()
    document_id = await store(me, read=True)
    path = f"/api/documents/{document_id}/pages/1/boxes"
    body = {"passage": 0, "pieces": ["one"]}

    assert (await client.post(path, json=body)).status_code == 401
    assert (await client.post(path, headers=theirs, json=body)).status_code == 404
    beyond = f"/api/documents/{document_id}/pages/4/boxes"
    assert (await client.post(beyond, headers=headers, json=body)).status_code == 404
    assert len(await boxes(client, headers, document_id, "two", page=2)) == 1


async def test_page_with_absurdly_much_text_is_shown_but_not_searched(client, visitor, store):
    headers, me = await visitor()
    with pymupdf.open() as doc:
        text = "\n".join(["word " * 100] * 800)  # 400,000 characters
        doc.new_page().insert_text((10, 10), text, fontsize=1, lineheight=1.0)
        document_id = await store(me, data=doc.tobytes(deflate=True), passages=["word"])

    assert await boxes(client, headers, document_id, "word") == []
    assert (await client.get(url(document_id), headers=headers)).status_code == 200


async def test_slow_pages_of_one_visitor_do_not_shut_out_another(
    make_client, visitor, store, monkeypatch
):
    client = await make_client(pdf_timeout_seconds=2)
    mine, me = await visitor()
    theirs, other = await visitor()
    slow, normal = await store(me), await store(other)
    # every page takes this long: under the limit, so no document ever counts as failed
    reader = pages_of(client)._reader
    monkeypatch.setattr(reader, "page_png", lambda path, page: time.sleep(1.2) or b"png")

    flood = [asyncio.create_task(client.get(url(slow), headers=mine)) for _ in range(19)]
    await asyncio.sleep(0.5)
    response = await client.get(url(normal), headers=theirs)

    assert response.status_code == 200
    assert {r.status_code for r in await asyncio.gather(*flood)} == {200, 503}
    assert pages_of(client)._waiting == pages_of(client)._queues == {}


async def test_a_failing_document_is_left_alone_longer_each_time(
    client, visitor, store, monkeypatch
):
    from app import pages
    from app.pdf import PdfTimeout

    now = 0
    monkeypatch.setattr(pages, "time", SimpleNamespace(monotonic=lambda: now))
    headers, me = await visitor()
    document_id = await store(me)
    fails, calls = True, []

    def page_png(path, page):
        calls.append(now)
        if fails:
            raise PdfTimeout
        return None if page > 3 else b"png"

    monkeypatch.setattr(pages_of(client)._reader, "page_png", page_png)

    async def tried(after, page=1):
        """Ask for a page that many seconds later. Did the reader get it?"""
        nonlocal now
        now += after
        before = len(calls)
        await client.get(url(document_id, page), headers=headers)
        return len(calls) > before

    assert await tried(0)
    for wait in (30, 60, 120, 240, 480, 960, 1920, 3600, 3600):
        assert not await tried(wait - 1), wait
        assert await tried(1), wait

    fails = False
    assert await tried(3600, page=4)  # there is no such page, which proves nothing
    fails = True
    assert await tried(0)
    assert not await tried(3599)

    fails = False
    assert await tried(1)  # a page that works: all is forgotten
    fails = True
    assert await tried(0)
    assert not await tried(29)
    assert await tried(1)


async def test_body_limit_fits_the_longest_quote(client, visitor, store, caplog):
    headers, me = await visitor()
    path = f"/api/documents/{await store(me, read=True)}/pages/1/boxes"
    headers["Content-Type"] = "application/json"
    # 600 characters that JSON writes as 12 bytes each
    longest = json.dumps({"passage": 0, "pieces": ["\N{GRINNING FACE}" * 60] * 10})
    huge = json.dumps({"passage": 0, "pieces": ["one"], "more": "secret words " * 1000})

    assert (await client.post(path, headers=headers, content=longest)).status_code == 200
    response = await client.post(path, headers=headers, content=huge)

    assert response.status_code == 413
    assert "secret" not in response.text + caplog.text


async def test_search_keeps_the_visitors_turn_but_not_the_readers(
    client, visitor, store, monkeypatch
):
    from app import pages

    mine, me = await visitor()
    theirs, other = await visitor()
    my_document, their_document = await store(me, read=True), await store(other)
    searching, started, finish = [], threading.Event(), threading.Event()

    def slow(words, passage, pieces):
        searching.append(pieces)
        started.set()
        finish.wait(10)
        return []

    monkeypatch.setattr(pages, "_boxes", slow)
    first = asyncio.create_task(boxes(client, mine, my_document, "one"))
    await asyncio.to_thread(started.wait, 10)
    second = asyncio.create_task(boxes(client, mine, my_document, "two"))
    response = await asyncio.wait_for(client.get(url(their_document), headers=theirs), 5)
    await asyncio.sleep(0.5)

    assert response.status_code == 200
    assert searching == [["one"]]  # the same visitor's next search waits for this one
    finish.set()
    assert [await first, await second] == [[], []]


@pytest.mark.parametrize("declared", [True, False], ids=["content-length", "chunked"])
@pytest.mark.parametrize("path", [f"/api/documents/{uuid4()}/pages/1/boxes", "/api/questions"])
async def test_huge_body_without_a_token_is_cut_off(client, path, declared):
    sent = 0

    async def body():
        nonlocal sent
        for _ in range(100):
            sent += 1
            yield b"0" * (64 * 1024)

    headers = {"Content-Type": "application/json"}
    if declared:
        headers["Content-Length"] = str(100 * 64 * 1024)
    response = await client.post(path, headers=headers, content=body())

    assert response.status_code == 413
    assert sent == 0 if declared else sent < 10
