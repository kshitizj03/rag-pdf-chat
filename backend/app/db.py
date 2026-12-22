from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg_pool import AsyncConnectionPool

MIGRATIONS = Path(__file__).parent.parent / "migrations"
# A connection can be dropped without notice. With these, a query on one fails after about 30 s
# instead of many minutes. No statement_timeout: a transaction pooler doesn't keep session state.
DEAD_CONNECTION = {
    "connect_timeout": 10,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 4,
    "tcp_user_timeout": 30_000,  # milliseconds, for data that was sent and never acknowledged
}
MIGRATION_LOCK = 1  # advisory lock key; any other use of advisory locks needs a different one


async def _register_vector(conn: psycopg.AsyncConnection) -> None:
    try:
        await register_vector_async(conn)
    except psycopg.ProgrammingError:
        pass  # empty database: migrate() creates the type, then replaces the connections
    await conn.rollback()  # the type lookup opened a transaction


def open_pool(url: str) -> AsyncConnectionPool:
    """Use as `async with open_pool(url) as pool`."""
    return AsyncConnectionPool(
        url,
        min_size=1,
        max_size=5,
        # a transaction pooler may run each transaction on another backend, so prepare nothing
        kwargs={"prepare_threshold": None, **DEAD_CONNECTION},
        configure=_register_vector,
        # a database that sleeps when idle drops connections while this process stays up
        check=AsyncConnectionPool.check_connection,
        open=False,
    )


async def migrate(pool: AsyncConnectionPool) -> list[str]:
    """Apply the .sql files not yet recorded, all or none, and return their names."""
    applied = []
    async with pool.connection() as conn, conn.transaction():
        # Processes starting together take turns. The lock ends with the transaction, so it
        # also holds behind a pooler that hands each transaction to a different server backend.
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", [MIGRATION_LOCK])
        await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        rows = await (await conn.execute("SELECT name FROM schema_migrations")).fetchall()
        done = {name for (name,) in rows}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("INSERT INTO schema_migrations VALUES (%s)", [path.name])
            applied.append(path.name)
    await pool.drain()  # connections opened before the vector type existed cannot read it
    return applied
