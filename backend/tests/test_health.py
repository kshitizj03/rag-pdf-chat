import os
import time

import httpx
import psycopg

from app.main import create_app


async def test_health(client):
    r = await client.get("/api/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})


# a database that sleeps when idle drops connections while the API stays up
async def test_health_after_the_database_drops_connections(client, database_url):
    assert (await client.get("/api/health")).status_code == 200
    async with await psycopg.AsyncConnection.connect(database_url, autocommit=True) as conn:
        cursor = await conn.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity"
            " WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )
        assert await cursor.fetchall()
    assert (await client.get("/api/health")).status_code == 200


async def test_health_when_the_database_is_down(client, database_url):
    name = psycopg.conninfo.conninfo_to_dict(database_url)["dbname"]
    server = os.environ["TEST_DATABASE_URL"]
    async with await psycopg.AsyncConnection.connect(server, autocommit=True) as conn:
        await conn.execute(f"ALTER DATABASE {name} ALLOW_CONNECTIONS false")
        await conn.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE datname = %s",
            [name],
        )
    started = time.monotonic()

    r = await client.get("/api/health")

    assert time.monotonic() - started < 5
    assert r.status_code == 503
    assert r.json().keys() == {"detail", "request_id"}


async def test_unexpected_error_hides_details(settings, caplog):
    app = create_app(settings)

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret detail")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/boom", headers={"Origin": settings.site_origin})

    assert r.status_code == 500
    assert "secret detail" not in r.text and r.json()["request_id"]
    assert r.json()["request_id"] in caplog.text
    # without this header the browser cannot read the message or the request ID
    assert r.headers["access-control-allow-origin"] == settings.site_origin


async def test_other_errors_have_the_same_shape(client):
    r = await client.get("/nothing-here", headers={"Origin": "http://elsewhere.example"})
    assert r.status_code == 404
    assert r.json().keys() == {"detail", "request_id"}
    assert "access-control-allow-origin" not in r.headers
