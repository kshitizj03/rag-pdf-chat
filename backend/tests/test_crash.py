"""Real worker processes, killed for real. The result must equal that of an undisturbed run."""

import asyncio
import os
import random
import signal
import socket
import time
from contextlib import suppress
from pathlib import Path

import pytest
from pdfs import make_pdf

from app.queue import claim

PAGES = 40
PAGES_PER_BATCH = 5
# 21 to 25 are a whole batch. No worker is killed around it, as nobody would notice its loss
BLANK = {4, 17, 21, 22, 23, 24, 25, 38}
ROWS = "SELECT page, position, header, text, embedding::text FROM passages ORDER BY page, position"

clean_rows = []  # of one undisturbed run, shared by the three cases


def page_text(page):
    if page in BLANK:
        return ""
    words = random.Random(page)  # the same text in every run
    lines = 45 if page % 3 == 0 else 5  # 45 lines are too many for one passage
    return "\n".join(
        f"Item {page}.{line}: sales of {words.randrange(10**6)} and costs of"
        f" {words.randrange(10**6)} in region {words.randrange(100)}"
        for line in range(lines)
    )


async def fetch(pool, query):
    async with pool.connection() as conn:
        return await (await conn.execute(query)).fetchall()


async def wait_for(pool, condition, seconds):
    """Poll until the document meets the SQL condition."""
    deadline = time.monotonic() + seconds
    while not await fetch(pool, f"SELECT 1 FROM documents WHERE {condition}"):
        assert time.monotonic() < deadline, await fetch(
            pool, "SELECT status, pages_done, attempts, error FROM documents"
        )
        await asyncio.sleep(0.02)


def session_processes(session):
    """Command lines of the living processes in a session, by pid."""
    found = {}
    for process in Path("/proc").glob("[0-9]*"):
        with suppress(FileNotFoundError, ProcessLookupError):  # it just ended
            state, _, _, its_session = (process / "stat").read_text().rpartition(")")[2].split()[:4]
            if int(its_session) == session and state != "Z":  # nobody reaps orphans in a container
                found[int(process.name)] = (process / "cmdline").read_text()
    return found


def pdf_child(session):
    processes = session_processes(session).items()
    return next((pid for pid, command in processes if "spawn_main" in command), None)


@pytest.mark.parametrize("batches_before_kill", [1, 3, 6])
async def test_killed_worker_loses_and_repeats_nothing(
    batches_before_kill, pool, add_pdf, fake_ai, start_worker, capfd
):
    data = make_pdf([page_text(page) for page in range(1, PAGES + 1)])
    options = {"lease_seconds": 2, "pages_per_batch": PAGES_PER_BATCH}
    if not clean_rows:
        await add_pdf(data)
        worker = start_worker(fake_ai(), **options)
        await wait_for(pool, "status = 'ready'", 20)
        worker.kill()
        worker.wait()
        clean_rows.extend(await fetch(pool, ROWS))
        await fetch(pool, "DELETE FROM documents RETURNING id")
    assert {row[0] for row in clean_rows} == set(range(1, PAGES + 1)) - BLANK
    assert any(position > 0 for _, position, *_ in clean_rows)

    await add_pdf(data)
    base_url = fake_ai(delay=0.3)
    worker_a = start_worker(base_url, **options)
    await wait_for(pool, f"pages_done >= {batches_before_kill * PAGES_PER_BATCH}", 20)
    delay = random.uniform(0, 0.3)  # up to one batch, so that the kill can land anywhere in it
    print(f"killed {delay:.3f} s after seeing the batch")
    await asyncio.sleep(delay)
    start_worker(base_url, **options)
    worker_a.kill()
    assert worker_a.wait() == -signal.SIGKILL
    [(status, done_at_kill)] = await fetch(pool, "SELECT status, pages_done FROM documents")
    assert status == "processing" and done_at_kill < PAGES  # it was in the middle of the work
    ids_at_kill = {id for (id,) in await fetch(pool, "SELECT id FROM passages")}
    assert ids_at_kill
    await wait_for(pool, "status = 'ready'", 20)

    assert await fetch(pool, ROWS) == clean_rows
    assert await fetch(pool, "SELECT pages_done, page_count FROM documents") == [(PAGES, PAGES)]
    # the second worker continued, it did not start again
    assert ids_at_kill <= {id for (id,) in await fetch(pool, "SELECT id FROM passages")}
    log = "".join(capfd.readouterr())  # stdout too
    assert "finished" in log
    assert not any(
        secret in log for secret in ("test-account", "test-token", "secret-name", "Item")
    )


@pytest.mark.parametrize("waiting_for", ["embedding", "stuck PDF child"])
async def test_sigterm_stops_cleanly(waiting_for, pool, add_pdf, start_worker, tmp_path):
    document_id = await add_pdf(make_pdf(["one"]))
    with socket.create_server(("127.0.0.1", 0)) as silent:  # accepts a request, never answers
        silent.setblocking(False)
        worker = start_worker(f"http://127.0.0.1:{silent.getsockname()[1]}")
        async with asyncio.timeout(20):
            if waiting_for == "embedding":
                request, _ = await asyncio.get_running_loop().sock_accept(silent)
            else:
                while not (child := pdf_child(worker.pid)):
                    await asyncio.sleep(0.01)
                os.kill(child, signal.SIGSTOP)  # like a file that hangs the parser

        started = time.monotonic()
        worker.terminate()
        exit_code = await asyncio.to_thread(worker.wait, 10)

        assert exit_code == 0
        if waiting_for == "embedding":
            request.close()
        else:
            with pytest.raises(BlockingIOError):  # it really was stuck before the embedding
                silent.accept()
    while session_processes(worker.pid):  # multiprocessing's own helper ends just after the worker
        await asyncio.sleep(0.01)
        assert time.monotonic() - started < 5
    assert time.monotonic() - started < 5
    assert list(tmp_path.iterdir()) == []
    lease = await claim(pool, lease_seconds=60, max_attempts=3)
    assert lease.document_id == document_id
    assert await fetch(pool, "SELECT attempts FROM documents") == [(1,)]  # by this claim only
