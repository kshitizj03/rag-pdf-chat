"""Turns uploads into passages. It can be killed at any moment and loses at most one batch."""

import asyncio
import logging
import os
import signal
import tempfile
import time
import traceback
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from app.config import Settings, get_settings
from app.db import migrate, open_pool
from app.embed import ProviderUnavailable, embed
from app.passages import Passage, split_page
from app.pdf import TOO_MUCH_TEXT, BadPdf, PdfReader
from app.queue import (
    Lease,
    LeaseLost,
    claim,
    clean_up,
    fail,
    finish,
    renew,
    retry_later,
    save_batch,
)

IDLE_SECONDS = 2
CLEAN_UP_SECONDS = 600
PROVIDER_RETRY_SECONDS = 900
ERROR_RETRY_SECONDS = 5

log = logging.getLogger(__name__)


def _describe(error: Exception) -> str:
    """Type and place only: the message of a database error can quote the visitor's text."""
    frames = traceback.extract_tb(error.__traceback__)
    places = " > ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames)
    return f"{type(error).__name__} at {places}"


async def _read(reader: PdfReader, method, *args):
    """Call the reader in a thread. Cancelling kills the child, which is what ends the thread."""
    call = asyncio.create_task(asyncio.to_thread(method, *args))
    try:
        return await asyncio.shield(call)
    except asyncio.CancelledError:
        while not call.done():
            reader.kill()  # repeated, because the thread may only just be starting the child
            await asyncio.wait({call}, timeout=0.1)
        call.exception()  # expected; asyncio logs the ones nobody looked at
        reader.close()
        raise


def _split(texts: list[str], first_page: int, filename: str) -> list[Passage]:
    pages = enumerate(texts, start=first_page)
    return [passage for page, text in pages for passage in split_page(text, page, filename)]


async def _load(pool: AsyncConnectionPool, lease: Lease, file) -> int:
    """Write the PDF to `file` and return how many passages are saved already."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT content, (SELECT count(*) FROM passages WHERE document_id = %(id)s)"
            " FROM document_files WHERE document_id = %(id)s",
            {"id": lease.document_id},
            binary=True,  # as text, the file would arrive at twice its size
        )
        row = await cursor.fetchone()
    if row is None:
        raise LeaseLost(lease.document_id)
    file.write(row[0])
    file.flush()
    return row[1]


async def _save_passages(
    pool: AsyncConnectionPool, lease: Lease, reader: PdfReader, settings: Settings
) -> None:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as file:
        path = Path(file.name)
        saved = await _load(pool, lease, file)
        page_count = await _read(reader, reader.page_count, path)
        if page_count > settings.max_pages:
            raise BadPdf(f"This PDF has more than {settings.max_pages} pages.")
        for start in range(lease.pages_done, page_count, settings.pages_per_batch):
            stop = min(start + settings.pages_per_batch, page_count)
            texts = await _read(reader, reader.read_pages, path, start, stop)
            passages = await asyncio.to_thread(_split, texts, start + 1, lease.filename)
            saved += len(passages)
            if saved > settings.max_passages:
                raise BadPdf(TOO_MUCH_TEXT)
            vectors = await embed([f"{p.header}\n{p.text}" for p in passages], settings)
            batch = list(zip(passages, vectors, strict=True))
            await save_batch(pool, lease, batch, stop, page_count, settings.lease_seconds)
        if not saved:
            raise BadPdf("No text found. Scanned PDFs are not supported.")


async def _keep_lease(pool: AsyncConnectionPool, lease: Lease, seconds: int) -> None:
    """Renew until cancelled. Ends by itself only with LeaseLost."""
    while True:
        await asyncio.sleep(seconds / 3)
        try:
            await renew(pool, lease, seconds)
        except LeaseLost:
            raise
        except Exception as error:
            log.warning("document %s: no renewal: %s", lease.document_id, _describe(error))


async def _save_while_leased(
    pool: AsyncConnectionPool, lease: Lease, reader: PdfReader, settings: Settings
) -> None:
    tasks = [
        asyncio.create_task(_save_passages(pool, lease, reader, settings)),
        asyncio.create_task(_keep_lease(pool, lease, settings.lease_seconds)),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in done:
        task.result()


async def _put_back(pool: AsyncConnectionPool, lease: Lease) -> None:
    """For a worker that is stopping. An error must not replace the cancellation."""
    try:
        await retry_later(pool, lease, 0, count_attempt=False)
        log.info("document %s postponed: the worker is stopping", lease.document_id)
    except Exception as error:  # the lease will run out
        log.warning("document %s not put back: %s", lease.document_id, _describe(error))


async def _claim(pool: AsyncConnectionPool, settings: Settings) -> Lease | None:
    """When cancelled, wait for the claim and undo it: it may have been committed already."""
    call = asyncio.create_task(claim(pool, settings.lease_seconds, settings.max_attempts))
    try:
        return await asyncio.shield(call)
    except asyncio.CancelledError:
        await asyncio.wait({call})
        if error := call.exception():
            log.warning("worker: %s", _describe(error))
        elif lease := call.result():
            await _put_back(pool, lease)
        raise


async def process(
    pool: AsyncConnectionPool, lease: Lease, reader: PdfReader, settings: Settings
) -> bool:
    """Finish the document, fail it or put it back. False if the model provider is away."""
    document_id = lease.document_id
    provider_answers = True
    try:
        try:
            await _save_while_leased(pool, lease, reader, settings)
            await finish(pool, lease)
            log.info("document %s finished", document_id)
        except BadPdf as error:
            await fail(pool, lease, error.reason)
            log.info("document %s failed: %s", document_id, error.reason)
        except ProviderUnavailable as error:
            provider_answers = False
            await retry_later(pool, lease, PROVIDER_RETRY_SECONDS, count_attempt=False)
            log.warning("document %s postponed: %s", document_id, error)
        except LeaseLost:
            raise
        except Exception as error:
            # Never repeat a failed save here: it may have been committed. Whoever claims the
            # document next continues from the progress in the database.
            log.warning("document %s postponed: %s", document_id, _describe(error))
            await retry_later(pool, lease, ERROR_RETRY_SECONDS, count_attempt=True)
    except LeaseLost:
        log.info("document %s was deleted or taken over", document_id)
    except asyncio.CancelledError:
        await _put_back(pool, lease)
        raise
    return provider_answers


async def run(settings: Settings) -> None:
    """Work through the queue until SIGTERM."""
    task = asyncio.current_task()

    def stop():
        if not task.cancelling():  # a second signal must not interrupt the tidying up
            task.cancel()

    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop)
    reader = PdfReader(settings.pdf_timeout_seconds)
    try:
        async with open_pool(settings.database_url) as pool:
            await migrate(pool)
            log.info("worker started")
            next_clean_up = 0
            # While the provider is away nothing is claimed: each claim downloads the whole PDF, and
            # the live database has a monthly limit on that
            provider_answers, next_try = True, 0
            while True:
                lease = None
                try:
                    if time.monotonic() >= next_clean_up:
                        next_clean_up = time.monotonic() + CLEAN_UP_SECONDS
                        await clean_up(pool)
                    if not provider_answers and time.monotonic() >= next_try:
                        next_try = time.monotonic() + PROVIDER_RETRY_SECONDS
                        await embed(["hello"], settings)
                        provider_answers = True
                        log.info("worker: the model provider is back")
                    if provider_answers:
                        lease = await _claim(pool, settings)
                    if lease:
                        provider_answers = await process(pool, lease, reader, settings)
                        next_try = time.monotonic() + PROVIDER_RETRY_SECONDS
                except ProviderUnavailable as error:
                    log.warning("worker: model provider still away: %s", error)
                except Exception as error:  # the database is away
                    log.error("worker: %s", _describe(error))
                    lease = None
                if lease is None:
                    await asyncio.sleep(IDLE_SECONDS)
    except asyncio.CancelledError:
        log.info("worker stopped")
    finally:
        reader.close()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # at INFO it logs full URLs, which contain the Cloudflare account id
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # its warnings can carry a database error's message, which can quote a row. The pool's say
    # that the database can't be reached
    logging.getLogger("psycopg").setLevel(logging.ERROR)
    logging.getLogger("psycopg.pool").setLevel(logging.WARNING)
    await run(get_settings())
    # a thread that still splits or embeds can't be stopped, and a normal exit would wait for it
    os._exit(0)
