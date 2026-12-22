import asyncio

import psycopg
import pytest

from app import db


async def test_migrate_runs_once(pool):  # the fixture has already migrated
    assert await db.migrate(pool) == []


async def test_two_processes_can_migrate_at_once(empty_pool):
    results = await asyncio.gather(db.migrate(empty_pool), db.migrate(empty_pool))
    assert sorted(map(len, results)) == [0, len(list(db.MIGRATIONS.glob("*.sql")))]


async def test_vectors_load_on_connections_opened_before_the_first_migration(empty_pool):
    await empty_pool.wait()
    await db.migrate(empty_pool)
    async with empty_pool.connection() as conn:
        row = await (await conn.execute("SELECT '[1,2]'::vector")).fetchone()
    assert not isinstance(row[0], str)


async def test_failed_migration_applies_nothing(empty_pool, tmp_path, monkeypatch):
    (tmp_path / "1.sql").write_text("CREATE TABLE first (id int)")
    (tmp_path / "2.sql").write_text("not sql")
    monkeypatch.setattr(db, "MIGRATIONS", tmp_path)
    with pytest.raises(psycopg.errors.SyntaxError):
        await db.migrate(empty_pool)
    async with empty_pool.connection() as conn:
        cursor = await conn.execute("SELECT to_regclass('first'), to_regclass('schema_migrations')")
        assert await cursor.fetchone() == (None, None)


async def test_no_statement_stays_prepared_on_the_server(pool):
    # a transaction pooler may hand the next transaction to a backend that never saw it
    async with pool.connection() as conn:
        await conn.execute("CREATE TEMP TABLE t (n int)")
        await conn.cursor().executemany("INSERT INTO t VALUES (%s)", [[1], [2]])
        cursor = await conn.execute("SELECT count(*) FROM pg_prepared_statements")
        assert await cursor.fetchone() == (0,)
