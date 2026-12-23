import asyncio
import re
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.rows import dict_row
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from app.limits import client_ip, record
from app.queue import wake
from app.visitors import current_visitor, visible_documents

# the first megabyte of an upload stays in memory, so nobody may hold one open for long
UPLOAD_SECONDS = 120

router = APIRouter()

_COLUMNS = (
    "id, filename, size_bytes, page_count, pages_done, status, error,"
    " visitor_id IS NULL AS shared, delete_after"
)


@asynccontextmanager
async def _uploaded_file(request: Request, max_bytes: int):
    """The one file in the body, still in its temporary file.

    The body is never read far past the limit.
    """
    too_big = HTTPException(413, f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
    max_body = max_bytes + 64 * 1024  # room for the multipart wrapping
    length = request.headers.get("content-length", "")
    if length.isdecimal() and int(length) > max_body:
        raise too_big
    received = 0

    async def receive():
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > max_body:
            raise too_big
        return message

    one_pdf = HTTPException(400, "Send one PDF in the field named file.")
    try:
        async with asyncio.timeout(UPLOAD_SECONDS):
            form = await Request(request.scope, receive).form(max_files=1, max_fields=0)
    except TimeoutError:
        # closed, because the rest of the body may still be on its way
        raise HTTPException(408, "The upload took too long.", {"Connection": "close"}) from None
    except ClientDisconnect:
        raise HTTPException(400, "The upload was interrupted.") from None
    except StarletteHTTPException as exc:
        if exc.status_code != 400:
            raise
        raise one_pdf from None  # the parser words its own errors
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise one_pdf
        if file.size > max_bytes:
            raise too_big
        yield file
    finally:
        await form.close()


def _label(filename: str) -> str:
    """The name is only shown to people, so keep no path and no control characters."""
    name = re.split(r"[/\\]", filename)[-1]
    return "".join(c for c in name if c.isprintable())[:200] or "document.pdf"


@router.get("/api/documents")
async def list_documents(request: Request, visitor_id: int = Depends(current_visitor)):
    async with request.app.state.pool.connection() as conn:
        ids = await visible_documents(conn, visitor_id)
        cursor = await conn.cursor(row_factory=dict_row).execute(
            f"SELECT {_COLUMNS} FROM documents WHERE id = ANY(%s)"
            " ORDER BY visitor_id IS NOT NULL, created_at DESC",
            [ids],
        )
        return await cursor.fetchall()


@router.post("/api/documents", status_code=202)
async def upload_document(request: Request, visitor_id: int = Depends(current_visitor)):
    settings = request.app.state.settings
    async with _uploaded_file(request, settings.max_upload_mb * 1024 * 1024) as file:
        if await file.read(4) != b"%PDF":
            raise HTTPException(400, "This file is not a PDF.")
        try:
            async with request.app.state.pool.connection() as conn, conn.transaction():
                await record(
                    conn,
                    "upload",
                    visitor_id,
                    client_ip(request, settings),
                    settings.uploads_per_visitor,
                    settings.uploads_per_ip,
                    settings.uploads_per_day,
                    salt=settings.ip_salt,
                )
                # Loaded only now: a refused upload never is, and the limits lock, held until
                # the commit, lets one accepted upload load at a time.
                await file.seek(0)
                content = await file.read()
                cursor = await conn.cursor(row_factory=dict_row).execute(
                    "INSERT INTO documents (visitor_id, filename, size_bytes, delete_after)"
                    " VALUES (%s, %s, %s, now() + make_interval(hours => %s))"
                    f" RETURNING {_COLUMNS}",
                    [visitor_id, _label(file.filename), len(content), settings.upload_ttl_hours],
                )
                document = await cursor.fetchone()
                await conn.execute(
                    "INSERT INTO document_files (document_id, content) VALUES (%s, %s)",
                    [document["id"], content],
                )
        finally:  # even after an error: it may have been committed all the same
            wake()
    return document


@router.delete("/api/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: UUID, request: Request, visitor_id: int = Depends(current_visitor)
):
    async with request.app.state.pool.connection() as conn:
        ids = await visible_documents(conn, visitor_id, only=[document_id])
        cursor = await conn.execute(
            # visible includes shared documents, which nobody may delete
            "DELETE FROM documents WHERE id = ANY(%s) AND visitor_id = %s",
            [ids, visitor_id],
        )
    if cursor.rowcount == 0:
        raise HTTPException(404, "No such document.")
    request.app.state.pages.forget(document_id)
