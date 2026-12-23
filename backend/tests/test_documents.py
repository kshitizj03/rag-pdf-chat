import asyncio
import tempfile
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from starlette.datastructures import UploadFile

from app import documents
from tests.pdfs import make_pdf

PDF = make_pdf(["Capital expenditure was 1,577."])
TOO_BIG = b"%PDF" + b"0" * (1024 * 1024 + 1)


async def upload(client, headers, content=PDF, filename="a.pdf"):
    files = {"file": (filename, content, "application/pdf")}
    return await client.post("/api/documents", headers=headers, files=files)


async def count(pool, table):
    async with pool.connection() as conn:
        cursor = await conn.execute(f"SELECT count(*) FROM {table}")
        return (await cursor.fetchone())[0]


async def test_upload_is_queued_and_listed(client, visitor, pool):
    headers, _ = await visitor()

    response = await upload(client, headers)

    assert response.status_code == 202
    document = response.json()
    delete_after = datetime.fromisoformat(document.pop("delete_after"))
    left = delete_after - datetime.now(UTC)
    assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)
    assert document == {
        "id": document["id"],
        "filename": "a.pdf",
        "size_bytes": len(PDF),
        "page_count": None,
        "pages_done": 0,
        "status": "queued",
        "error": None,
        "shared": False,
    }
    listed = (await client.get("/api/documents", headers=headers)).json()
    assert [d["id"] for d in listed] == [document["id"]]
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT content FROM document_files")
        assert (await cursor.fetchone())[0] == PDF


async def test_upload_wakes_the_worker_once_it_is_committed(
    client, visitor, database_url, monkeypatch
):
    seen = []

    def wake():
        with psycopg.connect(database_url) as conn:
            seen.append(conn.execute("SELECT count(*) FROM document_files").fetchone())

    monkeypatch.setattr(documents, "wake", wake)
    headers, _ = await visitor()

    await upload(client, headers, b"no PDF")
    assert seen == []
    await upload(client, headers)
    assert seen == [(1,)]


async def test_upload_whose_commit_was_not_confirmed_wakes_the_worker(
    client, visitor, pool, monkeypatch
):
    woken = []
    monkeypatch.setattr(documents, "wake", lambda: woken.append(1))
    headers, _ = await visitor()
    leave = psycopg.AsyncTransaction.__aexit__

    async def lose_the_connection(transaction, *exc):
        await leave(transaction, *exc)
        if transaction.connection.info.transaction_status == TransactionStatus.IDLE:
            raise psycopg.OperationalError("connection lost")

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.AsyncTransaction, "__aexit__", lose_the_connection)
        response = await upload(client, headers)

    assert response.status_code == 500
    assert await count(pool, "documents") == 1 and woken


async def test_upload_is_accepted_when_the_worker_cannot_be_woken(
    client, visitor, pool, monkeypatch, tmp_path, caplog
):
    headers, _ = await visitor()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))

    assert (await upload(client, headers)).status_code == 202

    assert "worker not woken: FileNotFoundError" in caplog.text


async def test_list_has_shared_first_then_newest_and_only_what_is_visible(
    client, visitor, make_document
):
    headers, me = await visitor()
    _, other = await visitor()
    older = await make_document(me)
    newer = await make_document(me)
    shared = await make_document()
    await make_document(other)
    await make_document(me, expired=True)

    listed = (await client.get("/api/documents", headers=headers)).json()

    assert [d["id"] for d in listed] == [str(shared), str(newer), str(older)]
    assert [d["shared"] for d in listed] == [True, False, False]


@pytest.mark.parametrize("method,path", [("GET", ""), ("POST", ""), ("DELETE", f"/{uuid4()}")])
async def test_token_is_required(client, method, path):
    response = await client.request(method, f"/api/documents{path}")

    assert response.status_code == 401


@pytest.mark.parametrize(
    "content,status", [(b"", 400), (b"hello", 400), (TOO_BIG, 413)], ids=["empty", "text", "big"]
)
async def test_bad_files_are_refused(make_client, visitor, pool, content, status):
    client = await make_client(max_upload_mb=1)
    headers, _ = await visitor()

    response = await upload(client, headers, content)

    assert response.status_code == status
    assert set(response.json()) == {"detail", "request_id"}
    assert await count(pool, "documents") == 0
    assert await count(pool, "usage_events WHERE kind = 'upload'") == 0


@pytest.mark.parametrize("declared", [True, False], ids=["content-length", "chunked"])
async def test_oversized_body_is_not_read_to_the_end(make_client, visitor, pool, declared):
    client = await make_client(max_upload_mb=1)
    headers, _ = await visitor()
    sent = 0

    async def body():
        nonlocal sent
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n%PDF'
        for _ in range(100):
            sent += 1
            yield b"0" * (256 * 1024)
        yield b"\r\n--x--\r\n"

    headers["Content-Type"] = "multipart/form-data; boundary=x"
    if declared:
        headers["Content-Length"] = str(100 * 256 * 1024)
    response = await client.post("/api/documents", headers=headers, content=body())

    assert response.status_code == 413
    assert sent == 0 if declared else sent < 10
    assert await count(pool, "documents") == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"data": {"file": "%PDF"}},
        {"files": {"other": ("a.pdf", PDF)}},
        {"files": [("file", ("a.pdf", PDF)), ("file", ("b.pdf", PDF))]},
        {"content": b"not multipart", "headers": {"Content-Type": "multipart/form-data"}},
        {"content": b"junk", "headers": {"Content-Type": "multipart/form-data; boundary=x"}},
    ],
    ids=["nothing", "field", "other-name", "two-files", "no-boundary", "junk"],
)
async def test_bad_requests_are_refused(client, visitor, pool, kwargs):
    headers, _ = await visitor()

    response = await client.post(
        "/api/documents", **{**kwargs, "headers": headers | kwargs.get("headers", {})}
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Send one PDF in the field named file."
    assert await count(pool, "documents") == 0
    assert await count(pool, "usage_events WHERE kind = 'upload'") == 0


async def test_refused_upload_is_never_loaded(make_client, visitor, monkeypatch):
    client = await make_client(uploads_per_visitor=1)
    headers, _ = await visitor()
    reads = []
    read = UploadFile.read

    async def spy(self, size=-1):
        reads.append(size)
        return await read(self, size)

    monkeypatch.setattr(UploadFile, "read", spy)
    assert (await upload(client, headers)).status_code == 202
    assert -1 in reads  # the spy does see a full read
    reads.clear()

    assert (await upload(client, headers)).status_code == 429
    assert reads == [4]


async def test_cancelled_upload_is_not_a_server_error(client, visitor, pool, caplog):
    headers, _ = await visitor()
    messages = [
        {"type": "http.request", "body": b"--x\r\n", "more_body": True},
        {"type": "http.disconnect"},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    # httpx cannot hang up halfway, so the app is called directly
    headers["Content-Type"] = "multipart/form-data; boundary=x"
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/documents",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    await client._transport.app(scope, receive, send)

    assert sent[0]["status"] == 400
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert await count(pool, "documents") == 0


async def test_upload_that_never_ends_is_cut_off(client, visitor, pool, monkeypatch):
    monkeypatch.setattr(documents, "UPLOAD_SECONDS", 0.2)
    headers, _ = await visitor()
    headers["Content-Type"] = "multipart/form-data; boundary=x"

    async def body():
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n%PDF'
        await asyncio.sleep(60)

    response = await asyncio.wait_for(
        client.post("/api/documents", headers=headers, content=body()), 5
    )

    assert response.status_code == 408
    assert response.json()["detail"] == "The upload took too long."
    assert await count(pool, "documents") == 0
    assert await count(pool, "usage_events WHERE kind = 'upload'") == 0


async def test_filename_is_only_a_label(client, visitor):
    headers, _ = await visitor()
    name = "../..\\é\x00" + "a" * 500 + ".pdf"
    # built by hand: httpx would percent-encode the NUL and the backslash
    body = (
        f'--x\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n\r\n'.encode()
        + PDF
        + b"\r\n--x--\r\n"
    )
    headers["Content-Type"] = "multipart/form-data; boundary=x"

    response = await client.post("/api/documents", headers=headers, content=body)

    assert response.status_code == 202
    assert response.json()["filename"] == "é" + "a" * 199


async def test_other_visitors_document_is_404(client, visitor, pool):
    mine, _ = await visitor()
    theirs, _ = await visitor()
    document_id = (await upload(client, mine)).json()["id"]

    refused = await client.delete(f"/api/documents/{document_id}", headers=theirs)
    unknown = await client.delete(f"/api/documents/{uuid4()}", headers=theirs)

    assert refused.status_code == unknown.status_code == 404
    assert refused.json()["detail"] == unknown.json()["detail"]
    assert await count(pool, "documents") == 1


@pytest.mark.parametrize("kind", ["shared", "expired"])
async def test_shared_or_expired_document_cannot_be_deleted(
    client, visitor, make_document, pool, kind
):
    headers, me = await visitor()
    document_id = (
        await make_document() if kind == "shared" else await make_document(me, expired=True)
    )

    refused = await client.delete(f"/api/documents/{document_id}", headers=headers)
    unknown = await client.delete(f"/api/documents/{uuid4()}", headers=headers)

    assert refused.status_code == 404
    assert refused.json()["detail"] == unknown.json()["detail"]
    assert await count(pool, "documents") == 1


async def test_delete_removes_file_and_passages(client, visitor, pool):
    headers, _ = await visitor()
    document_id = (await upload(client, headers)).json()["id"]
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO passages (document_id, page, position, header, text, embedding)"
            " VALUES (%s, 1, 0, 'h', 't', array_fill(0, ARRAY[384])::vector)",
            [document_id],
        )

    response = await client.delete(f"/api/documents/{document_id}", headers=headers)

    assert response.status_code == 204
    for table in ("documents", "document_files", "passages"):
        assert await count(pool, table) == 0
