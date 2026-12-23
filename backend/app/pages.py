"""Pages of a document as pictures, and where a quote stands on them."""

import asyncio
import shutil
import tempfile
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, field_validator

from app.citations import MAX_PIECES, MAX_QUOTE, locate
from app.pdf import BadPdf, PdfReader, PdfTimeout
from app.visitors import current_visitor, visible_documents

MAX_FILES = 5
# a cached file is removed this long after it was fetched: the document may have expired
FILE_SECONDS = 600
# a document that hung or broke the reader is left alone this long, twice as long after each
# further failure. Short at first, because the file may not have been the cause
FAILED_SECONDS = 30
MAX_FAILED_SECONDS = 3600
MAX_FAILED = 100
# requests of one visitor in the queue. The server takes 50 connections in all
MAX_WAITING = 20
# the longest quote takes 7,300 bytes when every character is written as two \u escapes
MAX_BODY_BYTES = 8 * 1024
NOT_SHOWN = "This page can't be shown right now."

router = APIRouter()


class Pages:
    """The API's one PDF reader, and the files it was last asked about."""

    def __init__(self, timeout_seconds: float):
        self._reader = PdfReader(timeout_seconds)  # its child starts on first use
        # one request at a time, so a file is fetched once and is not evicted before it is used
        # ponytail: requests for cached files wait too; one lock per document if that shows
        self._turn = asyncio.Lock()
        self._folder = Path(tempfile.mkdtemp(prefix="pages-"))  # only this user can enter it
        # least recently used first, each with the timer that removes it
        self._files: dict[Path, asyncio.TimerHandle] = {}
        self._in_use: Path | None = None  # None too once it has to go after this use
        # documents that failed: until when they are left alone, and for how long that was
        self._failed: dict[UUID, tuple[float, int]] = {}  # oldest first
        # both by visitor, and only while the visitor has a request here
        self._waiting: dict[int, int] = {}
        self._queues: dict[int, asyncio.Lock] = {}  # lets one of them at a time wait for _turn
        self._closed = False

    def _path(self, document_id: UUID) -> Path:
        return self._folder / f"{document_id}.pdf"

    def _has_failed(self, document_id: UUID) -> bool:
        return time.monotonic() < self._failed.get(document_id, (0, 0))[0]

    async def read(
        self,
        pool: AsyncConnectionPool,
        visitor_id: int,
        document_id: UUID,
        operation: str,
        page: int,
        client_gone: Callable[[], bool],
        then: Callable | None = None,
    ):
        """`PdfReader.<operation>` on the document, then `then` on its result, in a thread.

        `then` runs after the reader is free for others, but still as this visitor's one request.

        None if the document or the page is not there, or nobody waits for the answer any more.
        Raises PdfTimeout or BadPdf when it can't be done now.
        """
        waiting = self._waiting.get(visitor_id, 0)
        if self._has_failed(document_id) or waiting >= MAX_WAITING:
            raise PdfTimeout
        self._waiting[visitor_id] = waiting + 1
        # first behind the visitor's own requests: however many there are, others wait for one
        own = self._queues.setdefault(visitor_id, asyncio.Lock())
        held = []
        try:
            async with asyncio.timeout(self._reader.timeout_seconds):  # TimeoutError after that
                for lock in (own, self._turn):
                    await lock.acquire()
                    held.append(lock)
            if self._closed or self._has_failed(document_id):
                raise PdfTimeout
            if client_gone():
                return None
            result = await self._read(pool, document_id, operation, page)
            if then and result is not None:
                held.pop().release()  # _turn
                result = await asyncio.to_thread(then, result)
            return result
        except TimeoutError:
            raise PdfTimeout from None
        finally:
            for lock in reversed(held):
                lock.release()
            self._waiting[visitor_id] -= 1
            if not self._waiting[visitor_id]:
                del self._waiting[visitor_id], self._queues[visitor_id]

    async def _read(self, pool, document_id: UUID, operation: str, page: int):
        path = self._in_use = self._path(document_id)
        try:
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
                self._remove(path)
                loop = asyncio.get_running_loop()
                self._files[path] = loop.call_later(FILE_SECONDS, self.forget, document_id)
            else:
                self._files[path] = self._files.pop(path)
            for old in list(self._files)[:-MAX_FILES]:
                self._remove(old)

            method = getattr(self._reader, operation)
            call = asyncio.create_task(asyncio.to_thread(self._use, path, content, method, page))
            call.add_done_callback(partial(self._note_outcome, document_id))
            try:
                return await asyncio.shield(call)
            except asyncio.CancelledError:
                await asyncio.wait({call})  # the turn is held as long as the thread runs
                raise
        finally:
            if self._in_use != path:  # forgotten while it was fetched or read
                self._remove(path)
            self._in_use = None

    @staticmethod
    def _use(path: Path, content: bytes | None, method, page: int):
        if content is not None:
            part = path.with_suffix(".part")
            part.write_bytes(content)
            part.rename(path)
        return method(path, page)

    def _note_outcome(self, document_id: UUID, call: asyncio.Task) -> None:
        error = call.exception()
        if isinstance(error, (BadPdf, PdfTimeout)):
            _, last = self._failed.pop(document_id, (0, 0))
            seconds = min(2 * last, MAX_FAILED_SECONDS) or FAILED_SECONDS
            self._failed[document_id] = time.monotonic() + seconds, seconds
            if len(self._failed) > MAX_FAILED:
                del self._failed[next(iter(self._failed))]
        elif not error and call.result() is not None:  # None: no such page, which proves nothing
            self._failed.pop(document_id, None)

    def _remove(self, path: Path) -> None:
        if timer := self._files.pop(path, None):
            timer.cancel()
        path.unlink(missing_ok=True)

    def forget(self, document_id: UUID) -> None:
        """Remove the cached file now, or when the call that is using it has ended."""
        path = self._path(document_id)
        if path == self._in_use:
            self._in_use = None
        else:
            self._remove(path)

    async def close(self) -> None:
        self._closed = True
        turn = asyncio.create_task(self._turn.acquire())
        while not turn.done():
            self._reader.kill()  # repeated, because a thread may only just be starting the child
            await asyncio.wait({turn}, timeout=0.1)
        self._turn.release()  # those still waiting see _closed and leave
        await asyncio.to_thread(self._reader.close)
        for path in list(self._files):
            self._remove(path)
        shutil.rmtree(self._folder, ignore_errors=True)


async def _read(
    request: Request,
    visitor_id: int,
    document_id: UUID,
    operation: str,
    page: int,
    then: Callable | None = None,
):
    pool = request.app.state.pool
    async with pool.connection() as conn:
        visible = await visible_documents(conn, visitor_id, only=[document_id])
    if not visible:  # also when the file is still cached
        raise HTTPException(404, "No such page.")

    # request.is_disconnected() is always False behind the app's http middleware, so wait for it
    async def hang_up():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    watcher = asyncio.create_task(hang_up())
    pages = request.app.state.pages
    try:
        result = await pages.read(
            pool, visitor_id, document_id, operation, page, watcher.done, then
        )
    except (BadPdf, PdfTimeout):
        raise HTTPException(503, NOT_SHOWN) from None
    finally:
        watcher.cancel()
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


def _boxes(words: list[tuple], pieces: list[str]) -> list[list[float]]:
    """One box for each piece and line of the page, or none if the pieces aren't all there."""
    text, placed, line, above = "", [], 0, None
    for x0, y0, x1, y1, word in words:
        if above:
            # the line changes where a word's middle leaves the height of the word before it
            if above[0] <= (y0 + y1) / 2 <= above[1]:
                text += " "
            else:
                text += "\n"
                line += 1
        above = y0, y1
        placed.append((len(text), len(text) + len(word), line, (x0, y0, x1, y1)))
        text += word
    # first as lines that follow each other, then wherever on the page the pieces are
    spans = locate(pieces, text) or locate(pieces, text, max_skipped_lines=None) or []

    boxes = []
    for first, last in spans:
        lines = {}
        for start, end, line, (x0, y0, x1, y1) in placed:
            if start < last and end > first:
                box = lines.get(line, (x0, y0, x1, y1))
                lines[line] = [min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1)]
        boxes += lines.values()
    return boxes


class Quote(BaseModel):
    pieces: Annotated[list[str], Field(min_length=1, max_length=MAX_PIECES)]

    @field_validator("pieces")
    @classmethod
    def short_enough(cls, pieces: list[str]) -> list[str]:
        if sum(map(len, pieces)) > MAX_QUOTE:
            raise ValueError("too long")
        return pieces


@router.post("/api/documents/{document_id}/pages/{page}/boxes", max_body_size=MAX_BODY_BYTES)
async def page_boxes(
    document_id: UUID,
    page: int,
    quote: Quote,
    request: Request,
    visitor_id: int = Depends(current_visitor),
):
    search = partial(_boxes, pieces=quote.pieces)
    return {"boxes": await _read(request, visitor_id, document_id, "page_words", page, search)}
