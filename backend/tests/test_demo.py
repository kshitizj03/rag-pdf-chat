import os
import subprocess
import sys
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.queue import clean_up
from tests.pdfs import make_pdf

PDF = make_pdf(["Capital expenditure was 1,577."])


def add(database_url, *files, **env):
    """Run the real command."""
    return subprocess.run(
        [sys.executable, "-m", "app.demo", *map(str, files)],
        cwd=Path(__file__).parent.parent,
        env=os.environ | {"DATABASE_URL": database_url} | env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def write(folder, name, content=PDF):
    path = folder / name
    path.write_bytes(content)
    return path


async def rows(pool, sql):
    async with pool.connection() as conn:
        return await (await conn.execute(sql)).fetchall()


async def test_adds_a_report_every_visitor_can_ask(client, visitor, pool, database_url, tmp_path):
    result = add(database_url, write(tmp_path, "3M_2018_10K.pdf"))

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == f"3M_2018_10K.pdf: {len(PDF)} bytes, queued\n"
    document_id = str(uuid5(NAMESPACE_URL, "ask-and-cite/3M_2018_10K.pdf"))
    await clean_up(pool)
    for headers, _ in [await visitor(), await visitor()]:
        [document] = (await client.get("/api/documents", headers=headers)).json()
        assert document["id"] == document_id
        assert document["filename"] == "3M_2018_10K.pdf"
        assert (document["shared"], document["delete_after"]) == (True, None)
        response = await client.delete(f"/api/documents/{document_id}", headers=headers)
        assert response.status_code == 404
    assert await rows(pool, "SELECT content FROM document_files") == [(PDF,)]


async def test_running_it_twice_adds_nothing(pool, database_url, tmp_path):
    report = write(tmp_path, "a.pdf")
    add(database_url, report)
    async with pool.connection() as conn:
        await conn.execute("UPDATE documents SET status = 'ready'")
    before = await rows(pool, "SELECT * FROM documents")

    report.write_bytes(PDF + b"\n")  # the name decides, so a changed file is left out too
    result = add(database_url, report)

    assert result.returncode == 0
    assert result.stdout == f"a.pdf: {len(PDF)} bytes, ready\n"
    assert await rows(pool, "SELECT * FROM documents") == before
    assert await rows(pool, "SELECT content FROM document_files") == [(PDF,)]


async def test_refuses_what_is_not_a_pdf(pool, database_url, tmp_path):
    text = write(tmp_path, "notes.pdf", b"hello")
    big = write(tmp_path, "big.pdf", b"%PDF" + b"0" * (1024 * 1024))
    good = write(tmp_path, "good.pdf")

    result = add(database_url, text, big, good, MAX_UPLOAD_MB="1")

    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        "notes.pdf: 5 bytes, refused: not a PDF",
        f"big.pdf: {1024 * 1024 + 4} bytes, refused: larger than 1 MB",
        f"good.pdf: {len(PDF)} bytes, queued",
    ]
    assert await rows(pool, "SELECT filename FROM documents") == [("good.pdf",)]


async def test_shared_reports_dont_count_as_uploads(
    make_client, visitor, pool, database_url, tmp_path
):
    client = await make_client(uploads_per_visitor=1, uploads_per_ip=1, uploads_per_day=1)
    headers, _ = await visitor()

    result = add(database_url, write(tmp_path, "a.pdf"), write(tmp_path, "b.pdf"))

    assert result.returncode == 0
    assert await rows(pool, "SELECT * FROM usage_events WHERE kind = 'upload'") == []
    files = {"file": ("mine.pdf", PDF, "application/pdf")}
    response = await client.post("/api/documents", headers=headers, files=files)
    assert response.status_code == 202
