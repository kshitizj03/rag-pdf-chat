"""The documents table is the job queue. A worker holds a document under a lease token."""

import logging
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pgvector import Vector
from psycopg_pool import AsyncConnectionPool

from app.logs import describe
from app.passages import Passage

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Lease:
    document_id: UUID
    token: UUID
    pages_done: int
    filename: str


class LeaseLost(Exception):
    """The document is gone, or this worker no longer holds it."""


def _wake_file() -> Path:
    return Path(tempfile.gettempdir()) / "ask-and-cite-wake"


def wake() -> None:
    """Call it after an upload's transaction, so that an idle worker need not ask the database."""
    try:
        _wake_file().touch()
    except OSError as error:  # the upload is stored, and the slow poll will find it
        log.warning("worker not woken: %s", describe(error))


def woken_at() -> float:
    """When wake() was last called, 0 for never."""
    try:
        return _wake_file().stat().st_mtime
    except FileNotFoundError:
        return 0


async def claim(pool: AsyncConnectionPool, lease_seconds: int, max_attempts: int) -> Lease | None:
    """Take the oldest document that is waiting or was abandoned."""
    values = {"lease_seconds": lease_seconds, "max_attempts": max_attempts}
    async with pool.connection() as conn:
        # SKIP LOCKED here too, so that workers never wait for each other or deadlock
        cursor = await conn.execute(
            """
            UPDATE documents SET status = 'failed', error = 'This PDF could not be processed.',
                   lease_token = NULL, lease_expires_at = NULL
            WHERE id IN (
              SELECT id FROM documents
              WHERE attempts >= %(max_attempts)s
                AND (status = 'queued' OR (status = 'processing' AND lease_expires_at < now()))
              FOR UPDATE SKIP LOCKED
            )
            RETURNING id, error
            """,
            values,
        )
        failed = await cursor.fetchall()
        cursor = await conn.execute(
            """
            UPDATE documents SET status = 'processing', attempts = attempts + 1,
                   lease_token = gen_random_uuid(),
                   lease_expires_at = now() + make_interval(secs => %(lease_seconds)s)
            WHERE id = (
              SELECT id FROM documents
              WHERE run_after <= now() AND attempts < %(max_attempts)s
                AND (delete_after IS NULL OR delete_after > now())
                AND (status = 'queued' OR (status = 'processing' AND lease_expires_at < now()))
              ORDER BY run_after  -- not by age: one that keeps being put back would block the rest
              FOR UPDATE SKIP LOCKED LIMIT 1
            )
            RETURNING id, lease_token, pages_done, filename
            """,
            values,
        )
        row = await cursor.fetchone()
    for document_id, error in failed:
        log.warning("document %s failed: %s", document_id, error)
    return Lease(*row) if row else None


async def has_unfinished(pool: AsyncConnectionPool) -> bool:
    """Whether any document waits, for now or for later, or is held by any worker."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM documents WHERE status IN ('queued', 'processing')"
            " AND (delete_after IS NULL OR delete_after > now()))"
        )
        return (await cursor.fetchone())[0]


@asynccontextmanager
async def _held(pool: AsyncConnectionPool, lease: Lease):
    """A transaction in which nobody else can claim, change or delete the leased document."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT 1 FROM documents WHERE id = %s AND lease_token = %s FOR UPDATE",
            [lease.document_id, lease.token],
        )
        if not await cursor.fetchone():
            raise LeaseLost(lease.document_id)
        yield conn


async def renew(pool: AsyncConnectionPool, lease: Lease, lease_seconds: int) -> None:
    async with _held(pool, lease) as conn:
        await conn.execute(
            "UPDATE documents SET lease_expires_at = now() + make_interval(secs => %s)"
            " WHERE id = %s",
            [lease_seconds, lease.document_id],
        )


async def save_batch(
    pool: AsyncConnectionPool,
    lease: Lease,
    passages: list[tuple[Passage, list[float]]],
    pages_done: int,
    page_count: int,
    lease_seconds: int,
) -> None:
    """Save the passages and the progress they stand for, together or not at all."""
    async with _held(pool, lease) as conn:
        await conn.cursor().executemany(
            "INSERT INTO passages (document_id, page, position, header, text, embedding)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            [
                # a Vector is sent in binary, a list as text at several times the size
                (lease.document_id, p.page, p.position, p.header, p.text, Vector(v))
                for p, v in passages
            ],
        )
        await conn.execute(
            "UPDATE documents SET pages_done = %s, page_count = %s, attempts = 0,"
            " lease_expires_at = now() + make_interval(secs => %s) WHERE id = %s",
            [pages_done, page_count, lease_seconds, lease.document_id],
        )


async def finish(pool: AsyncConnectionPool, lease: Lease) -> None:
    async with _held(pool, lease) as conn:
        await conn.execute(
            "UPDATE documents SET status = 'ready', lease_token = NULL, lease_expires_at = NULL"
            " WHERE id = %s",
            [lease.document_id],
        )


async def fail(pool: AsyncConnectionPool, lease: Lease, reason: str) -> None:
    async with _held(pool, lease) as conn:
        await conn.execute(
            "UPDATE documents SET status = 'failed', error = %s,"
            " lease_token = NULL, lease_expires_at = NULL WHERE id = %s",
            [reason, lease.document_id],
        )


async def retry_later(
    pool: AsyncConnectionPool, lease: Lease, seconds: float, count_attempt: bool
) -> None:
    """Put the document back. Without count_attempt, the claim is not held against it."""
    async with _held(pool, lease) as conn:
        await conn.execute(
            "UPDATE documents SET status = 'queued',"
            " run_after = now() + make_interval(secs => %s),"
            " attempts = greatest(attempts - %s, 0),"
            " lease_token = NULL, lease_expires_at = NULL WHERE id = %s",
            [seconds, int(not count_attempt), lease.document_id],
        )


async def clean_up(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM documents WHERE delete_after <= now()")
        # the limits only look back 24 hours
        await conn.execute("DELETE FROM usage_events WHERE created_at < now() - interval '1 day'")
        await conn.execute("DELETE FROM visitors WHERE last_seen_at < now() - interval '30 days'")
