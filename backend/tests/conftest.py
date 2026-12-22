import os
from contextlib import AsyncExitStack
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo


@pytest.fixture
async def database_url():
    server = os.environ["TEST_DATABASE_URL"]
    name = f"test_{uuid4().hex}"
    async with await psycopg.AsyncConnection.connect(server, autocommit=True) as conn:
        await conn.execute(f"CREATE DATABASE {name}")
        yield make_conninfo(server, dbname=name)
        await conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


# app is imported inside the fixtures so that a broken module fails tests, not collection
@pytest.fixture
async def empty_pool(database_url):
    from app.db import open_pool

    async with open_pool(database_url) as pool:
        yield pool


@pytest.fixture
async def pool(empty_pool):
    from app.db import migrate

    await migrate(empty_pool)
    return empty_pool


@pytest.fixture
def settings(database_url):
    from app.config import Settings

    return Settings(database_url=database_url)


@pytest.fixture
async def make_client(settings):
    from app.main import create_app

    async with AsyncExitStack() as stack:

        async def make(**setting_overrides):
            app = create_app(settings.model_copy(update=setting_overrides))
            await stack.enter_async_context(app.router.lifespan_context(app))
            transport = httpx.ASGITransport(app=app)
            return await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url="http://test")
            )

        yield make


@pytest.fixture
async def client(make_client):
    return await make_client()


@pytest.fixture
def visitor(client, pool):
    """`await visitor()` makes a new one and returns (headers, visitor_id)."""

    async def make():
        token = (await client.post("/api/visitors")).json()["token"]
        async with pool.connection() as conn:
            cursor = await conn.execute("SELECT max(id) FROM visitors")
            (visitor_id,) = await cursor.fetchone()
        return {"Authorization": f"Bearer {token}"}, visitor_id

    return make


@pytest.fixture
def make_document(pool):
    async def make(visitor_id=None, status="ready", expired=False):
        # shared filings never expire, uploads expire later unless the test says they already did
        lifetime = "-1 minute" if expired else "1 day" if visitor_id else None
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "INSERT INTO documents (visitor_id, filename, size_bytes, status, delete_after)"
                " VALUES (%s, 'a.pdf', 1, %s, now() + %s::interval) RETURNING id",
                [visitor_id, status, lifetime],
            )
            return (await cursor.fetchone())[0]

    return make
