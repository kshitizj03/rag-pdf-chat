import secrets
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from psycopg import AsyncConnection

from app.limits import client_ip, record

router = APIRouter()


def _hash(token: str) -> bytes:
    return sha256(token.encode()).digest()


@router.post("/api/visitors", status_code=201)
async def create_visitor(request: Request):
    token = secrets.token_urlsafe(32)
    settings = request.app.state.settings
    async with request.app.state.pool.connection() as conn, conn.transaction():
        ip = client_ip(request, settings)
        await record(
            conn, "visitor", None, ip, 0, settings.visitors_per_ip, 0, salt=settings.ip_salt
        )
        await conn.execute("INSERT INTO visitors (token_hash) VALUES (%s)", [_hash(token)])
    return {"token": token}


async def current_visitor(request: Request) -> int:
    """Dependency: the id of the visitor whose bearer token came with the request."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    row = None
    if scheme.lower() == "bearer" and token:
        async with request.app.state.pool.connection() as conn:
            cursor = await conn.execute(
                "WITH found AS (SELECT id FROM visitors WHERE token_hash = %s),"
                " seen AS (UPDATE visitors SET last_seen_at = now() FROM found"
                "  WHERE visitors.id = found.id AND last_seen_at < now() - interval '1 hour')"
                " SELECT id FROM found",
                [_hash(token)],
            )
            row = await cursor.fetchone()
    if row is None:
        raise HTTPException(401, "Missing or unknown token.", {"WWW-Authenticate": "Bearer"})
    return row[0]


async def visible_documents(
    conn: AsyncConnection, visitor_id: int, only: list[UUID] | None = None, ready_only: bool = False
) -> list[UUID]:
    """The ids of shared documents and the visitor's own, never expired ones.

    Every read of documents or passages goes through this: it is what keeps visitors apart.
    `only` narrows the result to those ids, and an empty list means none.
    """
    cursor = await conn.execute(
        "SELECT id FROM documents"
        " WHERE (visitor_id IS NULL OR visitor_id = %(visitor)s)"
        " AND (delete_after IS NULL OR delete_after > now())"
        " AND (%(only)s::uuid[] IS NULL OR id = ANY(%(only)s::uuid[]))"
        " AND (status = 'ready' OR NOT %(ready_only)s)",
        {"visitor": visitor_id, "only": only, "ready_only": ready_only},
    )
    return [document_id for (document_id,) in await cursor.fetchall()]
