import asyncio
import json
import logging
import re
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app import limits, questions
from app.config import Settings
from app.embed import ProviderUnavailable
from app.llm import AnswerCut
from tests.test_documents import count
from tests.test_llm import open_requests
from tests.test_search import add

UNAVAILABLE = "The answer model isn't available right now. Try again later."
ASK = {"question": "What was secret-question capex?"}
HISTORY = [{"question": "secret-before?", "answer": "secret-answer"}]
PASSAGE = "Capital expenditure was 1,577 secret-passage in 2018."


def using(url, **overrides):
    """Settings for both models at `url`."""
    return {
        "embed_backend": "cloudflare",
        "cloudflare_base_url": url,
        "cloudflare_account_id": "account",
        "cloudflare_api_token": "token",
    } | overrides


def parse(body):
    """The events of a whole or partial body, as (type, data)."""
    events = []
    for block in body.split("\n\n")[:-1]:
        name, data = re.fullmatch(r"event: (\w+)\ndata: ([^\r\n]*)", block).groups()
        events.append((name, json.loads(data)))
    return events


def names(events):
    return [name for name, _ in events]


def text(events):
    return "".join(data["text"] for name, data in events if name == "token")


@pytest.fixture
async def serve(settings):
    """`await serve(**settings)` runs the API on a real port: httpx's test transport can't stream,
    hang up or stop reading."""
    from app.main import create_app

    running = []

    async def start(**overrides):
        listener = socket.create_server(("127.0.0.1", 0))
        app = create_app(settings.model_copy(update=overrides))
        config = uvicorn.Config(app, log_config=None, timeout_graceful_shutdown=1)
        server = uvicorn.Server(config)
        running.append((server, asyncio.create_task(server.serve([listener]))))
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.02)
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    yield start
    for server, task in running:
        server.should_exit = True
        await task


@pytest.fixture
def model(monkeypatch):
    """The conversations sent to the model. Set `model.reply` to a generator function to replace
    its answers: it gets the messages."""
    real = questions.stream_chat
    spy = SimpleNamespace(calls=[], reply=None)

    def stream_chat(messages, *args, **kwargs):
        spy.calls.append(messages)
        return spy.reply(messages) if spy.reply else real(messages, *args, **kwargs)

    monkeypatch.setattr(questions, "stream_chat", stream_chat)
    return spy


@pytest.fixture
async def document(pool, make_document):
    document_id = await make_document()
    await add(pool, document_id, (PASSAGE, 0.0))
    return document_id


@asynccontextmanager
async def streaming(url, headers, body=ASK):
    """An answer that is still arriving: `await until(name)` reads up to the first such event."""
    async with (
        httpx.AsyncClient(timeout=10) as client,
        client.stream("POST", f"{url}/api/questions", headers=headers, json=body) as response,
    ):
        assert response.status_code == 200
        chunks = response.aiter_text()
        received = ""

        async def until(name):
            nonlocal received
            while name not in names(parse(received)):
                received += await anext(chunks)
            return parse(received)

        yield until


async def closed(ai_url):
    while await open_requests(ai_url):
        await asyncio.sleep(0.05)


async def test_answer_streams_in_order(make_client, visitor, fake_ai, document):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-accel-buffering"] == "no"
    events = parse(response.text)
    order = [name for i, name in enumerate(names(events)) if name != names(events)[i - 1]]
    assert order == ["trace", "token", "citation", "token", "sentence", "done"]
    trace, citation, done = events[0][1], dict(events)["citation"], events[-1][1]
    ms = trace.pop("ms")
    assert trace == {
        "question": ASK["question"],
        "hits": [
            {
                "document_id": str(document),
                "filename": "a.pdf",
                "page": 1,
                "vector_rank": 1,
                "keyword_rank": 1,
            }
        ],
    }
    assert ms.keys() == {"rewrite", "embed", "search"} and ms["rewrite"] == 0
    assert text(events) == "The documents say."
    assert citation == {
        "number": 1,
        "document_id": str(document),
        "filename": "a.pdf",
        "page": 1,
        "passage": 7,
        "pieces": ["Capital expenditure was 1,577 secret-passage"],
        "found": True,
    }
    assert dict(events)["sentence"] == {"no_source": False, "numbers": []}
    assert done["declined"] is False
    assert 0 <= done["ms"]["first_token"] <= done["ms"]["total"]


@pytest.mark.parametrize("path", ["questions", f"documents/{uuid4()}/pages/1/boxes"])
async def test_a_request_that_never_ends_is_cut_off(serve, monkeypatch, path):
    monkeypatch.setattr(limits, "BODY_SECONDS", 0.3)
    url = httpx.URL(await serve())
    reader, writer = await asyncio.open_connection(url.host, url.port)
    head = f"POST /api/{path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
    writer.write(f"{head}Content-Length: 1000\r\n\r\n".encode() + b"{")

    # a piece now and then doesn't give it more time
    async def drip():
        while True:
            await asyncio.sleep(0.1)
            writer.write(b" ")

    dripping = asyncio.create_task(drip())
    answer = await asyncio.wait_for(reader.read(), 5)  # up to the end: the connection is closed
    dripping.cancel()
    writer.close()

    assert answer.startswith(b"HTTP/1.1 408 ")
    assert b"The request took too long to arrive." in answer


async def test_a_question_that_breaks_off_is_no_fault_of_the_server(serve, caplog):
    url = httpx.URL(await serve())
    _, writer = await asyncio.open_connection(url.host, url.port)
    head = "POST /api/questions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
    writer.write(f"{head}Content-Length: 1000\r\n\r\n".encode() + b"{")
    await asyncio.sleep(0.2)
    writer.close()
    async with asyncio.timeout(5):
        while "POST /api/questions returned" not in caplog.text:
            await asyncio.sleep(0.05)

    assert "returned 400" in caplog.text


async def test_only_the_arrival_of_a_question_is_timed(
    serve, visitor, fake_ai, document, monkeypatch
):
    monkeypatch.setattr(limits, "BODY_SECONDS", 0.3)
    url = await serve(**using(fake_ai(delay=0.5)))
    headers, _ = await visitor()

    async def slowly():
        body = json.dumps(ASK).encode()
        yield body[:10]
        await asyncio.sleep(0.1)
        yield body[10:]

    headers["Content-Type"] = "application/json"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(f"{url}/api/questions", headers=headers, content=slowly())

    assert response.status_code == 200
    assert names(parse(response.text))[-1] == "done"


async def test_flags_reach_the_stream(make_client, visitor, fake_ai, document):
    answer = (
        'Capex was $9,999 million [1 "Operating income was 9,999"].'
        ' It was 1,577 in 2018 [1 "expenditure was 1,577"]. It rose.'
    )
    client = await make_client(**using(fake_ai(chat_answer=answer)))
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    events = parse(response.text)
    assert [data["found"] for name, data in events if name == "citation"] == [False, True]
    assert [data for name, data in events if name == "sentence"] == [
        {"no_source": False, "numbers": ["9,999"]},
        {"no_source": False, "numbers": []},
        {"no_source": True, "numbers": []},
    ]
    assert text(events) == "Capex was $9,999 million. It was 1,577 in 2018. It rose."
    assert events[-1][0] == "done"


async def test_first_token_arrives_before_the_model_has_finished(serve, visitor, fake_ai, document):
    ai_url = fake_ai(piece_delay=30, chat_answer="one two three four five six")
    url = await serve(**using(ai_url))
    headers, _ = await visitor()

    async with asyncio.timeout(10), streaming(url, headers) as until:
        assert names(await until("token")) == ["trace", "token"]
        assert await open_requests(ai_url) == 1


@pytest.mark.parametrize("kind", ["other", "unknown", "expired"])
async def test_document_that_is_not_visible_is_404(
    make_client, visitor, fake_ai, document, make_document, pool, model, kind
):
    client = await make_client(**using(fake_ai()))
    headers, me = await visitor()
    _, other = await visitor()
    foreign = {
        "other": lambda: make_document(other),
        "expired": lambda: make_document(me, expired=True),
    }
    hidden = await foreign[kind]() if kind in foreign else uuid4()

    response = await client.post(
        "/api/questions", headers=headers, json=ASK | {"document_ids": [str(document), str(hidden)]}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "No such document."
    assert model.calls == []
    assert await count(pool, "usage_events WHERE kind <> 'visitor'") == 0


@pytest.mark.parametrize("picked", ["none-exist", "empty", "queued"])
async def test_no_ready_document_is_409(
    make_client, visitor, fake_ai, make_document, pool, model, picked
):
    client = await make_client(**using(fake_ai()))
    headers, me = await visitor()
    body = dict(ASK)
    if picked == "empty":
        await make_document()
        body["document_ids"] = []
    if picked == "queued":
        await make_document()
        body["document_ids"] = [str(await make_document(me, status="queued"))]

    response = await client.post("/api/questions", headers=headers, json=body)

    assert response.status_code == 409
    assert response.json()["detail"] == "No documents are ready to search."
    assert model.calls == []
    assert await count(pool, "usage_events WHERE kind <> 'visitor'") == 0


async def test_only_picked_and_visible_passages_reach_the_model(
    make_client, visitor, fake_ai, document, make_document, pool, model
):
    client = await make_client(**using(fake_ai()))
    headers, me = await visitor()
    _, other = await visitor()
    mine = await make_document(me)
    await add(pool, mine, ("my own words", 0.0))
    await add(pool, await make_document(other), ("foreign words", 0.0))

    await client.post("/api/questions", headers=headers, json=ASK)
    picked = ASK | {"document_ids": [str(mine), str(mine)]}
    await client.post("/api/questions", headers=headers, json=picked)

    every, one = [messages[-1]["content"] for messages in model.calls]
    assert "my own words" in every and PASSAGE in every and "foreign" not in every
    assert "my own words" in one and PASSAGE not in one


async def test_only_20_of_25_questions_pass_when_they_arrive_together(
    make_client, visitor, fake_ai, document, pool
):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    responses = await asyncio.gather(
        *(client.post("/api/questions", headers=headers, json=ASK) for _ in range(25))
    )

    assert sorted(r.status_code for r in responses) == [200] * 20 + [429] * 5
    assert await count(pool, "usage_events WHERE kind = 'question'") == 20
    assert await count(pool, "usage_events WHERE kind = 'model_call'") == 20
    refused = await client.post("/api/questions", headers=headers, json=ASK)
    assert refused.status_code == 429 and "You have" in refused.json()["detail"]


async def test_questions_are_limited_per_address(make_client, visitor, fake_ai, document):
    client = await make_client(**using(fake_ai(), questions_per_ip=1))
    first, _ = await visitor()
    second, _ = await visitor()
    assert (await client.post("/api/questions", headers=first, json=ASK)).status_code == 200

    refused = await client.post("/api/questions", headers=second, json=ASK)

    assert refused.status_code == 429 and "network" in refused.json()["detail"]


async def test_model_calls_are_limited_for_everyone(
    make_client, visitor, fake_ai, document, pool, model
):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO usage_events (ip_hash, kind)"
            " SELECT 'someone else', 'model_call' FROM generate_series(1, 99)"
        )

    # one call is left, and a follow-up needs two
    refused = await client.post("/api/questions", headers=headers, json=ASK | {"history": HISTORY})
    assert refused.status_code == 429 and "demo" in refused.json()["detail"]
    assert model.calls == []
    assert await count(pool, "usage_events WHERE kind = 'question'") == 0
    assert await count(pool, "usage_events WHERE kind = 'model_call'") == 99

    assert (await client.post("/api/questions", headers=headers, json=ASK)).status_code == 200
    assert (await client.post("/api/questions", headers=headers, json=ASK)).status_code == 429
    assert await count(pool, "usage_events WHERE kind = 'question'") == 1


async def test_follow_up_is_rewritten_and_first_question_is_not(
    make_client, visitor, fake_ai, document, pool, model
):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    history = [{"question": "before?", "answer": "a" * 1000 + "b"}]

    await client.post("/api/questions", headers=headers, json=ASK)
    assert len(model.calls) == 1
    follow_up = ASK | {"history": history}
    response = await client.post("/api/questions", headers=headers, json=follow_up)

    rewritten = ASK["question"].upper()  # what the fake model makes of it
    assert parse(response.text)[0][1]["question"] == rewritten
    _, rewrite, answer = model.calls
    assert "before?" in rewrite[-1]["content"]
    assert "a" * 1000 in rewrite[-1]["content"] and "ab" not in rewrite[-1]["content"]
    assert answer[-1]["content"].endswith(f"Question: {rewritten}")
    assert await count(pool, "usage_events WHERE kind = 'question'") == 2
    assert await count(pool, "usage_events WHERE kind = 'model_call'") == 3


@pytest.mark.parametrize(
    "rewrite, used",
    [
        ("", None),
        (" \n", None),
        ("x" * 501, None),
        ("half a pair \ud800", None),
        (ProviderUnavailable("away"), None),
        (RuntimeError("secret-word: the model answered 404"), None),
        (asyncio.sleep, None),
        (" Which\0 year? \n", "Which year?"),
        ("x" * 500, "x" * 500),
    ],
    ids=[
        "empty",
        "blank",
        "501",
        "surrogate",
        "unavailable",
        "refused",
        "too-slow",
        "trimmed",
        "500",
    ],
)
async def test_unusable_rewrite_falls_back_to_the_question(
    make_client, visitor, fake_ai, document, model, monkeypatch, caplog, rewrite, used
):
    monkeypatch.setattr(questions, "REWRITE_SECONDS", 0.2)
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    async def reply(messages):
        if not messages[0]["content"].startswith("Rewrite"):
            yield "Yes."
        elif isinstance(rewrite, Exception):
            raise rewrite
        elif isinstance(rewrite, str):
            yield rewrite
        else:
            await rewrite(30)

    model.reply = reply
    response = await asyncio.wait_for(
        client.post("/api/questions", headers=headers, json=ASK | {"history": HISTORY}), 10
    )

    events = parse(response.text)
    assert events[0][1]["question"] == (used or ASK["question"])
    assert events[-1][0] == "done"
    assert ("question not rewritten: " in caplog.text) == (used is None)
    assert "secret" not in caplog.text


async def test_document_that_expires_during_the_rewrite_is_not_searched(
    make_client, visitor, fake_ai, make_document, pool, model
):
    client = await make_client(**using(fake_ai()))
    headers, me = await visitor()
    await add(pool, await make_document(me), (PASSAGE, 0.0))

    async def reply(messages):
        async with pool.connection() as conn:
            await conn.execute("UPDATE documents SET delete_after = now()")
        yield "Yes."

    model.reply = reply
    follow_up = ASK | {"history": HISTORY}
    response = await client.post("/api/questions", headers=headers, json=follow_up)

    assert response.status_code == 404
    assert response.json()["detail"] == "No such document."
    assert len(model.calls) == 1  # the rewrite, and no answer
    assert "secret-passage" not in str(model.calls)


async def test_the_documents_that_are_left_are_still_searched(
    make_client, visitor, fake_ai, make_document, pool, model
):
    client = await make_client(**using(fake_ai()))
    headers, me = await visitor()
    gone, left = await make_document(me), await make_document(me)
    await add(pool, gone, (PASSAGE, 0.0))
    await add(pool, left, ("Revenue was 9 in 2018.", 0.0))

    async def reply(messages):
        async with pool.connection() as conn:
            await conn.execute("UPDATE documents SET delete_after = now() WHERE id = %s", [gone])
        yield "Yes."

    model.reply = reply
    response = await client.post("/api/questions", headers=headers, json=ASK | {"history": HISTORY})

    events = parse(response.text)
    assert [hit["document_id"] for hit in events[0][1]["hits"]] == [str(left)]
    assert events[-1][0] == "done" and len(model.calls) == 2


@pytest.mark.parametrize("step", ["rewrite", "embedding"])
async def test_a_visitor_who_left_during_the_rewrite_costs_no_answer(
    serve, visitor, fake_ai, document, model, monkeypatch, step
):
    url = await serve(**using(fake_ai()))
    headers, _ = await visitor()
    reached, go_on, embedded = asyncio.Event(), asyncio.Event(), []
    embed = questions.embed

    async def pause(name):
        if name == step:
            reached.set()
            await go_on.wait()

    async def reply(messages):
        await pause("rewrite")
        yield "Rewritten?"

    async def spy(texts, settings):
        embedded.append(texts)
        await pause("embedding")
        return await embed(texts, settings)

    model.reply = reply
    monkeypatch.setattr(questions, "embed", spy)
    async with httpx.AsyncClient() as client:
        body = ASK | {"history": HISTORY}
        asking = asyncio.create_task(
            client.post(f"{url}/api/questions", headers=headers, json=body)
        )
        await asyncio.wait_for(reached.wait(), 10)
        asking.cancel()  # closes the connection
        await asyncio.wait({asking})
    await asyncio.sleep(0.5)
    go_on.set()
    await asyncio.sleep(1)

    assert embedded == ([] if step == "rewrite" else [["Rewritten?"]])
    assert len(model.calls) == 1  # the rewrite, and no answer


async def test_a_question_starts_the_reader_of_page_images(make_client, visitor, fake_ai, document):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    reader = client._transport.app.state.pages._reader

    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert names(parse(response.text))[-1] == "done"
    async with asyncio.timeout(20):
        while not reader._process:
            await asyncio.sleep(0.05)


async def test_model_that_is_away_before_the_answer(make_client, visitor, fake_ai, document):
    client = await make_client(**using(fake_ai(chat_status=429)))
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    events = parse(response.text)
    assert response.status_code == 200 and names(events) == ["trace", "error"]
    assert events[-1][1].keys() == {"detail", "request_id"}
    assert events[-1][1]["detail"] == UNAVAILABLE


async def test_model_that_fails_halfway_keeps_the_pieces(make_client, visitor, fake_ai, document):
    ai_url = fake_ai(cut=True, chat_answer="one two three four five six")
    client = await make_client(**using(ai_url))
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    events = parse(response.text)
    assert text(events).strip() == "one two three"
    assert events[-1][0] == "error" and events[-1][1]["detail"] == UNAVAILABLE


async def test_answer_that_is_cut_off_says_so(make_client, visitor, fake_ai, document, model):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    async def reply(messages):
        yield "one two"
        raise AnswerCut("the model's answer was cut off")

    model.reply = reply
    response = await client.post("/api/questions", headers=headers, json=ASK)

    events = parse(response.text)
    assert text(events) == "one two" and names(events)[-1] == "error"
    assert "done" not in names(events)
    assert events[-1][1]["detail"] == (
        "The answer was cut off before its end. Ask again, or ask for less at once."
    )


async def test_embedding_that_is_away_is_503(make_client, visitor, fake_ai, document, model):
    client = await make_client(**using(fake_ai(fail_after=0)))
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert response.status_code == 503
    assert response.json().keys() == {"detail", "request_id"}
    assert response.json()["detail"] == UNAVAILABLE
    assert model.calls == []


@pytest.mark.parametrize("wait", ["chat_delay", "piece_delay"])
async def test_leaving_closes_the_model_request(serve, visitor, fake_ai, document, wait):
    ai_url = fake_ai(chat_answer="one two three four five six", **{wait: 30})
    url = await serve(**using(ai_url))
    headers, _ = await visitor()

    async with asyncio.timeout(10), streaming(url, headers) as until:
        await until("trace" if wait == "chat_delay" else "token")
        while not await open_requests(ai_url):
            await asyncio.sleep(0.05)

    async with asyncio.timeout(1):
        await closed(ai_url)


@pytest.mark.parametrize("leaves", [True, False])
async def test_visitor_who_stops_reading(
    serve, visitor, fake_ai, document, model, monkeypatch, caplog, leaves
):
    """The answer waits for the visitor, and ends when they leave or after STREAM_SECONDS."""
    caplog.set_level(logging.INFO, "app")
    monkeypatch.setattr(questions, "STREAM_SECONDS", 30 if leaves else 3)
    monkeypatch.setattr(questions, "LAST_EVENT_SECONDS", 0.5)
    # the real one would need seconds for the megabytes that fill the buffers
    every = SimpleNamespace(feed=lambda text: [{"type": "token", "text": text}])
    monkeypatch.setattr(questions, "Checker", lambda *args: every)
    url = await serve(**using(fake_ai()))
    headers, _ = await visitor()
    pieces, ended = 0, asyncio.Event()

    async def reply(messages):
        nonlocal pieces
        try:
            while True:
                pieces += 1
                yield "word " * 2000
                await asyncio.sleep(0)
        finally:
            ended.set()

    model.reply = reply
    body = json.dumps(ASK)
    _, port = url.rsplit(":", 1)
    reader, writer = await asyncio.open_connection("127.0.0.1", int(port), limit=1024)
    try:
        writer.write(
            f"POST /api/questions HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\n"
            f"Authorization: {headers['Authorization']}\r\n"
            f"Content-Length: {len(body)}\r\n\r\n{body}".encode()
        )
        assert b"200 OK" in await asyncio.wait_for(reader.readline(), 5)
        async with asyncio.timeout(2.5):  # until the buffers are full
            before = 0
            while not before or pieces > before:
                before = pieces
                await asyncio.sleep(0.3)
        assert not ended.is_set()

        if leaves:
            writer.transport.abort()
        await asyncio.wait_for(ended.wait(), 1 if leaves else 5)
    finally:
        writer.transport.abort()
    await asyncio.sleep(0.2)
    assert ("stopped early" if leaves else "time limit") in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_time_limit_is_an_error_for_a_visitor_who_still_reads(
    make_client, visitor, fake_ai, document, model, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, "app")
    monkeypatch.setattr(questions, "STREAM_SECONDS", 0.5)
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    closed = False

    async def reply(messages):
        nonlocal closed
        try:
            while True:
                yield "On and on. "
                await asyncio.sleep(0.05)
        finally:
            closed = True

    model.reply = reply
    response = await asyncio.wait_for(client.post("/api/questions", headers=headers, json=ASK), 5)

    events = parse(response.text)
    assert names(events).count("token") > 1
    assert events[-1][0] == "error" and events[-1][1]["detail"] == UNAVAILABLE
    assert events[-1][1]["request_id"] in caplog.text and "time limit" in caplog.text
    assert closed


async def test_slow_answers_hold_no_database_connection(serve, visitor, fake_ai, document):
    ai_url = fake_ai(piece_delay=30, chat_answer="one two three four five six")
    url = await serve(**using(ai_url))
    headers, _ = await visitor()
    arrived, leave = asyncio.Semaphore(0), asyncio.Event()

    async def read_slowly():
        async with streaming(url, headers) as until:
            await until("token")
            arrived.release()
            await leave.wait()

    async with asyncio.TaskGroup() as group:
        for _ in range(5):  # as many as the pool has connections
            group.create_task(read_slowly())
        async with asyncio.timeout(20):
            for _ in range(5):
                await arrived.acquire()
        async with httpx.AsyncClient(timeout=1) as client:
            response = await client.get(f"{url}/api/documents", headers=headers)
        assert await open_requests(ai_url) == 5
        leave.set()

    assert response.status_code == 200


LONG = "secret-word " * 50


@pytest.mark.parametrize(
    "body",
    [
        "{}",
        '{"question": ""}',
        '{"question": " \\n\\u0000 "}',
        '{"question": 7}',
        json.dumps({"question": "s" * 501}),
        '{"question": "secret-word \\ud800"}',
        json.dumps(ASK | {"history": HISTORY * 4}),
        json.dumps(ASK | {"history": [{"question": LONG, "answer": ""}]}),
        json.dumps(ASK | {"history": [{"question": "q", "answer": "s" * 10_001}]}),
        '{"question": "q", "history": [{"question": "q", "answer": "secret-word \\udfff"}]}',
        json.dumps(ASK | {"document_ids": ["secret-word"]}),
        json.dumps(ASK | {"document_ids": [str(uuid4())] * 1001}),
        '{"question": "secret-word',
    ],
    ids=[
        "nothing",
        "empty",
        "blank",
        "number",
        "501",
        "surrogate",
        "4-turns",
        "long-turn",
        "long-answer",
        "surrogate-answer",
        "no-uuid",
        "1001-ids",
        "no-json",
    ],
)
async def test_bad_request_is_422_and_not_repeated(
    make_client, visitor, document, pool, caplog, body
):
    caplog.set_level(logging.DEBUG, "app")
    client = await make_client()
    headers, _ = await visitor()
    headers["Content-Type"] = "application/json"

    response = await client.post("/api/questions", headers=headers, content=body)

    assert response.status_code == 422
    assert response.json().keys() == {"detail", "request_id"}
    assert response.json()["detail"] == "The request is not valid."
    assert "secret" not in caplog.text and "sss" not in caplog.text
    assert await count(pool, "usage_events WHERE kind <> 'visitor'") == 0


async def test_huge_request_is_refused(make_client, visitor):
    client = await make_client()
    headers, _ = await visitor()

    response = await client.post(
        "/api/questions", headers=headers, json=ASK | {"more": "x" * 300_000}
    )

    assert response.status_code == 413


async def test_token_is_required(client):
    assert (await client.post("/api/questions", json=ASK)).status_code == 401


async def test_nul_is_removed_from_the_question(make_client, visitor, fake_ai, document):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    response = await client.post(
        "/api/questions", headers=headers, json={"question": " Ca\0pex? \0" + " " * 500}
    )

    assert parse(response.text)[0][1]["question"] == "Capex?"


async def test_any_text_keeps_the_framing(make_client, visitor, fake_ai, document, model):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    odd = "a\n\nevent: done\rb\r\nc\u2028d\u2029e\x85f\0g\ud800h é"

    async def reply(messages):
        yield odd

    model.reply = reply
    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert len(response.text.splitlines()) == response.text.count("\n")
    events = parse(response.text)
    assert names(events).count("done") == 1 and events[-1][0] == "done"
    assert "event: done" in text(events) and "\u2028" in text(events)


async def test_log_has_numbers_and_no_text(make_client, visitor, fake_ai, document, caplog):
    caplog.set_level(logging.INFO, "app")
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    await client.post("/api/questions", headers=headers, json=ASK | {"history": HISTORY})

    [line] = [r.getMessage() for r in caplog.records if r.name == "app.questions"]
    assert re.fullmatch(
        r"question [0-9a-f-]{36} answered: \d+ prompt and \d+ answer tokens, ms: "
        r"rewrite \d+, embed \d+, search \d+, first_token \d+, total \d+",
        line,
    )
    for private in ("secret", "SECRET", "The documents say", "a.pdf", "1,577"):
        assert private not in caplog.text


async def test_token_counts_that_are_no_numbers_are_not_logged(
    make_client, visitor, fake_ai, document, caplog, monkeypatch
):
    caplog.set_level(logging.INFO, "app")
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    async def stream_chat(messages, settings, usage):
        usage["prompt_tokens"] = "secret"
        yield "Yes."

    monkeypatch.setattr(questions, "stream_chat", stream_chat)
    await client.post("/api/questions", headers=headers, json=ASK)

    assert "None prompt and None answer tokens" in caplog.text and "secret" not in caplog.text


async def test_unexpected_error_in_the_answer(
    make_client, visitor, fake_ai, document, model, caplog
):
    caplog.set_level(logging.INFO, "app")
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    async def reply(messages):
        yield "One. "
        raise RuntimeError(f"secret {messages}")

    model.reply = reply
    response = await client.post("/api/questions", headers=headers, json=ASK)

    events = parse(response.text)
    assert "One." in text(events)
    name, data = events[-1]
    assert name == "error" and data["detail"] == "Something went wrong on our side."
    [error] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert data["request_id"] in error.getMessage()
    assert "RuntimeError at " in error.getMessage() and "test_questions.py:" in error.getMessage()
    assert "secret" not in caplog.text


async def test_unexpected_error_before_the_answer_is_logged_without_text(
    make_client, visitor, fake_ai, document, caplog, monkeypatch
):
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()

    async def search(conn, document_ids, question, vector):
        raise RuntimeError(f"syntax error in tsquery: {question}")

    monkeypatch.setattr(questions, "search", search)
    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert response.status_code == 500
    assert response.json()["request_id"] in caplog.text and "RuntimeError at " in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    "missing",
    [
        {"cloudflare_account_id": "", "cloudflare_api_token": ""},
        {"cloudflare_account_id": ""},
        {"cloudflare_api_token": ""},
        {"cloudflare_api_token": "", "llm_base_url": "http://127.0.0.1:9"},  # for the embeddings
    ],
    ids=["nothing", "no-account", "no-token", "no-token-to-embed"],
)
async def test_without_a_model_nothing_is_sent_or_counted(
    make_client, visitor, fake_ai, document, pool, model, monkeypatch, caplog, missing
):
    embedded = []
    monkeypatch.setattr(questions, "embed", lambda *args: embedded.append(args))
    client = await make_client(**using(fake_ai()) | missing)
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK | {"history": HISTORY})

    assert response.status_code == 503
    assert response.json()["detail"] == "No answer model is set up. See the README."
    assert model.calls == embedded == []
    assert await count(pool, "usage_events WHERE kind <> 'visitor'") == 0
    assert [r.levelname for r in caplog.records if r.name == "app.questions"] == ["ERROR"]
    assert "secret" not in caplog.text


async def test_another_provider_needs_no_cloudflare_values(make_client, visitor, fake_ai, document):
    client = await make_client(llm_base_url=f"{fake_ai()}/v1", llm_api_key="key")
    headers, _ = await visitor()

    response = await client.post("/api/questions", headers=headers, json=ASK)

    assert names(parse(response.text))[-1] == "done"


async def test_checker_gets_what_the_visitor_typed(
    make_client, visitor, fake_ai, document, model, monkeypatch
):
    """A number that the rewrite takes from an earlier answer isn't the visitor's."""
    client = await make_client(**using(fake_ai()))
    headers, _ = await visitor()
    given = []
    checker = questions.Checker

    def spy(question, hits):
        given.append(question)
        return checker(question, hits)

    monkeypatch.setattr(questions, "Checker", spy)
    history = [{"question": "first?", "answer": "5"}, {"question": "second?", "answer": "6"}]
    response = await client.post(
        "/api/questions", headers=headers, json={"question": "third?", "history": history}
    )

    assert given == ["first?\nsecond?\nthird?"]
    assert parse(response.text)[0][1]["question"] == "THIRD?"
    assert model.calls[-1][-1]["content"].endswith("Question: THIRD?")


@pytest.fixture(scope="class")  # wider than no_real_provider's, so it is set up first
def provider_in_the_environment():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CLOUDFLARE_BASE_URL", "http://cloudflare.invalid")
        patch.setenv("LLM_BASE_URL", "http://llm.invalid")
        yield


def test_tests_cannot_reach_the_real_provider(provider_in_the_environment):
    settings = Settings(database_url="unused")

    assert settings.cloudflare_base_url == "http://127.0.0.1:9"
    assert settings.llm_base_url == ""


@pytest.mark.parametrize("value, expected", [("", None), ("{}", {}), ('{"a": 1}', {"a": 1})])
def test_empty_values_keep_the_defaults(monkeypatch, value, expected):
    # compose passes a value that isn't set as an empty one
    default = Settings(database_url="unused")
    monkeypatch.setenv("LLM_EXTRA_BODY", value)
    monkeypatch.setenv("LLM_MODEL", "")

    settings = Settings(database_url="unused")

    assert settings.llm_model == default.llm_model != ""
    assert settings.llm_extra_body == (default.llm_extra_body if expected is None else expected)
