"""`python -m app.demo FILE...` adds PDFs as example reports, which every visitor can ask about.

A report has no owner and never expires. Its id comes from its file name, because recorded
answers refer to it, so adding it again changes nothing.
"""

import asyncio
import sys
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.config import Settings
from app.db import migrate, open_pool
from app.documents import _label
from app.visitors import visible_documents


async def main(paths: list[str]) -> bool:
    """False if a file was refused."""
    settings = Settings()
    accepted = True
    async with open_pool(settings.database_url) as pool:
        await migrate(pool)
        for path in map(Path, paths):
            name, content = _label(path.name), path.read_bytes()
            refused = None
            if not content.startswith(b"%PDF"):
                refused = "not a PDF"
            elif len(content) > settings.max_upload_mb * 1024 * 1024:
                refused = f"larger than {settings.max_upload_mb} MB"
            if refused:
                accepted = False
                print(f"{name}: {len(content)} bytes, refused: {refused}")
                continue
            document_id = uuid5(NAMESPACE_URL, f"ask-and-cite/{name}")
            async with pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "WITH added AS (INSERT INTO documents (id, filename, size_bytes)"
                    " VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id)"
                    " INSERT INTO document_files SELECT id, %s FROM added",
                    [document_id, name, len(content), content],
                )
                ids = await visible_documents(conn, None, only=[document_id])  # no visitor asks
                cursor = await conn.execute(
                    "SELECT size_bytes, status FROM documents WHERE id = ANY(%s)", [ids]
                )
                size, status = await cursor.fetchone()
            print(f"{name}: {size} bytes, {status}")
    return accepted


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main(sys.argv[1:])) else 1)
