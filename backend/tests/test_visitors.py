from hashlib import sha256
from typing import Annotated

import httpx
from fastapi import Depends

from app.main import create_app


async def test_token_works_and_only_its_hash_is_stored(client, pool):
    r = await client.post("/api/visitors")
    assert r.status_code == 201
    token = r.json()["token"]
    assert len(token) >= 43

    async with pool.connection() as conn:
        rows = await (await conn.execute("SELECT * FROM visitors")).fetchall()
    assert len(rows) == 1
    assert not any(token in str(v) or token.encode().hex() in str(v) for v in rows[0])
    assert sha256(token.encode()).digest() in rows[0]


async def test_missing_or_wrong_token_is_401(settings):
    from app.visitors import current_visitor

    app = create_app(settings)

    @app.get("/whoami")
    async def whoami(visitor_id: Annotated[int, Depends(current_visitor)]):
        return visitor_id

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        token = (await client.post("/api/visitors")).json()["token"]
        ok = await client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200

        for header in [None, "Bearer x", "Bearer", f"Basic {token}", token]:
            headers = {"Authorization": header} if header else {}
            r = await client.get("/whoami", headers=headers)
            assert r.status_code == 401, header
            assert r.json().keys() == {"detail", "request_id"}


async def test_last_seen_is_updated_at_most_once_an_hour(settings, visitor, pool):
    from app.visitors import current_visitor

    headers, visitor_id = await visitor()
    app = create_app(settings)

    @app.get("/whoami")
    async def whoami(seen: Annotated[int, Depends(current_visitor)]):
        return seen

    async def age_after_a_request(age):
        async with pool.connection() as conn:
            await conn.execute("UPDATE visitors SET last_seen_at = now() - %s::interval", [age])
        assert (await client.get("/whoami", headers=headers)).json() == visitor_id
        async with pool.connection() as conn:
            query = "SELECT now() - last_seen_at > interval '1 minute' FROM visitors"
            return (await (await conn.execute(query)).fetchone())[0]

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        assert await age_after_a_request("50 minutes") is True  # left alone
        assert await age_after_a_request("70 minutes") is False  # refreshed


async def test_visible_documents(pool, visitor, make_document):
    from app.visitors import visible_documents

    _, a = await visitor()
    _, b = await visitor()
    shared = await make_document()
    own = await make_document(a)
    queued = await make_document(a, status="queued")
    theirs = await make_document(b)
    await make_document(a, expired=True)
    await make_document(expired=True)

    async with pool.connection() as conn:

        async def see(**kwargs):
            return sorted(await visible_documents(conn, a, **kwargs))

        assert await see() == sorted([shared, own, queued])
        assert await see(ready_only=True) == sorted([shared, own])
        assert await see(only=[own, theirs]) == [own]
        assert await see(only=[theirs]) == []
        assert await see(only=[]) == []  # nothing picked must not mean everything
