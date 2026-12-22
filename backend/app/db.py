from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg_pool import AsyncConnectionPool

MIGRATIONS = Path(__file__).parent.parent / "migrations"
MIGRATION_LOCK = 1  # advisory lock key; any other use of advisory locks needs a different one


async def _register_vector(conn: psycopg.AsyncConnection) -> None:
    try:
        await register_vector_async(conn)
    except psycopg.ProgrammingError:
        pass  # empty database: migrate() creates the type, then replaces the connections
    await conn.rollback()  # the type lookup opened a transaction


def open_pool(url: str) -> AsyncConnectionPool:
    """Use as `async with open_pool(url) as pool`."""
    return AsyncConnectionPool(url, min_size=1, max_size=5, configure=_register_vector, open=False)


async def migrate(pool: AsyncConnectionPool) -> list[str]:
    """Apply the .sql files not yet recorded and return their names."""
    applied = []
    async with pool.connection() as conn:
        await conn.set_autocommit(True)
        # held until unlocked, so processes starting together take turns
        await conn.execute("SELECT pg_advisory_lock(%s)", [MIGRATION_LOCK])
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)"
            )
            rows = await (await conn.execute("SELECT name FROM schema_migrations")).fetchall()
            done = {name for (name,) in rows}
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name in done:
                    continue
                async with conn.transaction():
                    await conn.execute(path.read_text(encoding="utf-8"))
                    await conn.execute("INSERT INTO schema_migrations VALUES (%s)", [path.name])
                applied.append(path.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s)", [MIGRATION_LOCK])
            await conn.set_autocommit(False)
    await pool.drain()  # connections opened before the vector type existed cannot read it
    return applied
