"""Pages of a document as pictures."""

import asyncio
import shutil
import tempfile
import threading
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from psycopg_pool import AsyncConnectionPool

from app.pdf import BadPdf, PdfReader, PdfTimeout
from app.visitors import current_visitor, visible_documents

MAX_FILES = 5
NOT_SHOWN = "This page can't be shown right now."

router = APIRouter()


class Pages:
    """The API's one PDF reader, and the files it was last asked about."""

    def __init__(self, timeout_seconds: float):
        self._reader = PdfReader(timeout_seconds)  # its child starts on first use
        # only for the threads: a cancelled request gives up its turn while its thread still runs
        self._lock = threading.Lock()
        # one request at a time, so a file is fetched once and is not removed before it is used
        # ponytail: requests for cached files wait too; one lock per document if that shows
        self._turn = asyncio.Lock()
        self._folder = Path(tempfile.mkdtemp(prefix="pages-"))  # only this user can enter it
        self._recent: dict[Path, None] = {}  # oldest first

    def _path(self, document_id: UUID) -> Path:
        return self._folder / f"{document_id}.pdf"

    async def read(self, pool: AsyncConnectionPool, document_id: UUID, operation: str, page: int):
        """`PdfReader.<operation>` on the document. None if it or the page is not there."""
        path = self._path(document_id)
        async with self._turn:
            content = None
            if not path.exists():
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT content FROM document_files WHERE document_id = %s",
                        [document_id],
                        binary=True,  # as text, the file would arrive at twice its size
                    )
                    row = await cursor.fetchone()
                if row is None:
                    return None
                content = row[0]
            method = getattr(self._reader, operation)
            return await asyncio.to_thread(self._use, path, content, method, page)

    def _use(self, path: Path, content: bytes | None, method, page: int):
        with self._lock:
            if content is not None:
                part = path.with_suffix(".part")
                part.write_bytes(content)
                part.rename(path)
            self._recent.pop(path, None)
            self._recent[path] = None
            for old in list(self._recent)[:-MAX_FILES]:
                self._remove(old)
            return method(path, page)

    def _remove(self, path: Path) -> None:
        self._recent.pop(path, None)
        path.unlink(missing_ok=True)

    def forget(self, document_id: UUID) -> None:
        self._remove(self._path(document_id))

    def close(self) -> None:
        self._reader.kill()  # ends a call that is running, so the lock comes free
        with self._lock:
            self._reader.close()
        shutil.rmtree(self._folder, ignore_errors=True)


async def _read(request: Request, visitor_id: int, document_id: UUID, operation: str, page: int):
    pool = request.app.state.pool
    async with pool.connection() as conn:
        visible = await visible_documents(conn, visitor_id, only=[document_id])
    if not visible:  # also when the file is still cached
        raise HTTPException(404, "No such page.")
    try:
        result = await request.app.state.pages.read(pool, document_id, operation, page)
    except (BadPdf, PdfTimeout):
        raise HTTPException(503, NOT_SHOWN) from None
    if result is None:
        raise HTTPException(404, "No such page.")
    return result


@router.get("/api/documents/{document_id}/pages/{page}.png")
async def page_image(
    document_id: UUID, page: int, request: Request, visitor_id: int = Depends(current_visitor)
):
    png = await _read(request, visitor_id, document_id, "page_png", page)
    headers = {"Cache-Control": "private, max-age=86400", "Vary": "Authorization"}
    return Response(png, media_type="image/png", headers=headers)
