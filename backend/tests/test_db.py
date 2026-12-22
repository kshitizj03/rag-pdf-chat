import asyncio

from app import db


async def test_migrate_runs_once(pool):  # the fixture has already migrated
    assert await db.migrate(pool) == []


async def test_two_processes_can_migrate_at_once(empty_pool):
    results = await asyncio.gather(db.migrate(empty_pool), db.migrate(empty_pool))
    assert sorted(map(len, results)) == [0, 1]


async def test_vectors_load_on_connections_opened_before_the_first_migration(empty_pool):
    await empty_pool.wait()
    await db.migrate(empty_pool)
    async with empty_pool.connection() as conn:
        row = await (await conn.execute("SELECT '[1,2]'::vector")).fetchone()
    assert not isinstance(row[0], str)
