import asyncio
import os
import signal
from uuid import uuid4

import psycopg
import pytest

from tests.pdfs import make_pdf

PDF = make_pdf(["one", "two", "three"])


@pytest.fixture
def store(make_document, pool):
    """`await store(visitor_id)` is a document with its file, and returns its id."""

    async def make(visitor_id=None, data=PDF, **kwargs):
        document_id = await make_document(visitor_id, **kwargs)
        async with pool.connection() as conn:
            await conn.execute("INSERT INTO document_files VALUES (%s, %s)", [document_id, data])
        return document_id

    return make


@pytest.fixture
def file_reads(monkeypatch):
    """Collects one item for every time a document's file is read from the database."""
    reads = []
    execute = psycopg.AsyncConnection.execute

    async def spy(self, query, *args, **kwargs):
        if str(query).startswith("SELECT content FROM document_files"):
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


async def test_five_files_are_kept_where_only_the_app_can_read(client, visitor, store):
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
    documents = [await store(me), await store(me)]
    pool = client._transport.app.state.pool

    with pages_of(client)._lock:  # the reader is busy
        requests = [asyncio.create_task(client.get(url(d), headers=headers)) for d in documents]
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
