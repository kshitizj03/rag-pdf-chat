import os
import signal
import subprocess
import sys
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo


@pytest.fixture(autouse=True)
def no_real_provider(request, monkeypatch):
    """Nothing listens there. A test that needs a provider names its own, and only `live` ones
    reach the real one."""
    if not request.node.get_closest_marker("live"):
        monkeypatch.setenv("CLOUDFLARE_BASE_URL", "http://127.0.0.1:9")
        monkeypatch.setenv("LLM_BASE_URL", "")  # it would be used instead of a test's own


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


@pytest.fixture
def fake_ai():
    """`fake_ai(delay=0, fail_after=None)` starts one in a new process, returns its base URL.

    Other keywords are fake_ai's options, e.g. `chat_delay=1, cut=True`.
    """
    processes = []

    def start(delay=0, fail_after=None, **options):
        command = [sys.executable, "-m", "tests.fake_ai", "--delay", str(delay)]
        if fail_after is not None:
            command += ["--fail-after", str(fail_after)]
        for name, value in options.items():
            flag = "--" + name.replace("_", "-")
            command += [flag] if value is True else [flag, str(value)]
        process = subprocess.Popen(
            command, cwd=Path(__file__).parent.parent, stdout=subprocess.PIPE, text=True
        )
        processes.append(process)
        ready = process.stdout.readline().split()  # blocks until it listens, empty if it died
        assert ready[:1] == ["ready"], "fake_ai did not start"
        return f"http://127.0.0.1:{ready[1]}/client/v4"

    yield start
    for process in processes:
        process.kill()
        process.communicate()


@pytest.fixture
def add_pdf(pool):
    """`await add_pdf(data)` queues a shared document and returns its id."""

    async def add(data):
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "WITH d AS (INSERT INTO documents (filename, size_bytes)"
                " VALUES ('secret-name.pdf', %s) RETURNING id)"
                " INSERT INTO document_files SELECT id, %s FROM d RETURNING document_id",
                [len(data), data],
            )
            return (await cursor.fetchone())[0]

    return add


@pytest.fixture
def start_worker(database_url, tmp_path):
    """`start_worker(base_url, **settings)` starts a real one. A failed test shows its output."""
    processes = []

    def start(base_url, **settings):
        settings = {
            "database_url": database_url,
            "embed_backend": "cloudflare",
            "cloudflare_base_url": base_url,
            "cloudflare_account_id": "test-account",
            "cloudflare_api_token": "test-token",
            "tmpdir": tmp_path,
        } | settings
        env = os.environ | {name.upper(): str(value) for name, value in settings.items()}
        process = subprocess.Popen(
            [sys.executable, "-m", "app"],
            cwd=Path(__file__).parent.parent,
            env=env,
            start_new_session=True,  # so that its PDF child can be found and killed too
        )
        processes.append(process)
        return process

    yield start
    for process in processes:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
