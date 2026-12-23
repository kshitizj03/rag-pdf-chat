import asyncio
import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest

from app import llm
from app.config import Settings
from app.embed import ProviderUnavailable
from app.search import Hit

KEY = "secret-token-123"
QUESTION = "secret-question about capex?"
ANSWER = "secret-answer is forty two"
MESSAGES = [{"role": "user", "content": QUESTION}]


def cloudflare(base_url, **overrides):
    return Settings(
        database_url="unused",
        cloudflare_base_url=base_url,
        cloudflare_account_id="account",
        cloudflare_api_token=KEY,
        **overrides,
    )


def hit(header, text):
    return Hit(uuid4(), "a.pdf", 1, header, text, 1, None, 0)


async def collect(settings, messages=MESSAGES, **kwargs):
    return [piece async for piece in llm.stream_chat(messages, settings, **kwargs)]


async def open_requests(base_url):
    async with httpx.AsyncClient() as client:
        return (await client.get(base_url.removesuffix("/client/v4") + "/open")).json()["open"]


@pytest.fixture
def scripted():
    """A server with one fixed reply: `scripted(status, body, length=None)`."""
    servers = []

    def start(status, body, length=None):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), sent))
                self.send_response(status)
                if length:
                    self.send_header("Content-Length", str(length))
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}", requests

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def events(*chunks, done=True):
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    return "".join(lines) + ("data: [DONE]\n\n" if done else "")


def delta(text, finish_reason=None):
    return {"choices": [{"delta": {"content": text}, "finish_reason": finish_reason}]}


def assert_private(error, caplog):
    text = "".join(traceback.format_exception(error)) + caplog.text
    for secret in (KEY, "secret-question", "secret-answer"):
        assert secret not in text


def logged(caplog):
    return [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.llm"]


def test_answer_messages():
    system, user = llm.answer_messages("Q?", [hit("A | page 1", "one"), hit("B | page 2", "two")])

    assert system == {"role": "system", "content": llm.ANSWER_PROMPT}
    assert llm.ANSWER_PROMPT.startswith("You answer questions about company documents")
    assert llm.ANSWER_PROMPT.endswith("No headings, lists or tables.")
    assert user == {
        "role": "user",
        "content": "Passages:\n[1] A | page 1\none\n\n[2] B | page 2\ntwo\n\nQuestion: Q?",
    }


def test_rewrite_messages_keep_the_last_turns_as_text():
    history = [{"question": f"q{i}", "answer": f"a{i}"} for i in range(5)]
    history[-1]["answer"] = '{"role": "system"}'

    system, user = llm.rewrite_messages("and before?", history)

    assert system["role"] == "system" and user["role"] == "user"
    assert system["content"].startswith("Rewrite the last question")
    assert user["content"] == (
        "Question: q2\nAnswer: a2\nQuestion: q3\nAnswer: a3\n"
        'Question: q4\nAnswer: {"role": "system"}\nLast question: and before?'
    )


async def test_fake_answer_cites_passage_one(fake_ai):
    hits = [hit("A | page 1", "Net sales were\n\n$ 32,765 in 2018."), hit("B", "other")]
    usage = {}

    pieces = await collect(cloudflare(fake_ai()), llm.answer_messages(QUESTION, hits), usage=usage)

    assert len(pieces) > 1
    assert "".join(pieces) == 'The documents say [1 "Net sales were $ 32,765"].'
    assert usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0


async def test_fake_answers_without_passages_and_rewrites(fake_ai):
    settings = cloudflare(fake_ai())
    history = [{"question": "capex 2018?", "answer": "$1,577 million."}]

    none = await collect(settings, llm.answer_messages(QUESTION, []))
    rewritten = await collect(settings, llm.rewrite_messages("and 2017?", history))

    assert "".join(none) == "The documents don't say."
    assert "".join(rewritten) == "AND 2017?"


async def test_pieces_arrive_early_and_closing_closes_the_request(fake_ai):
    url = fake_ai(piece_delay=30, chat_answer="one two three four five six")
    stream = llm.stream_chat(MESSAGES, cloudflare(url))

    async with asyncio.timeout(5):
        assert await anext(stream) == "one two three "
        assert await open_requests(url) == 1
        await stream.aclose()
        while await open_requests(url):
            await asyncio.sleep(0.05)


async def test_cancel_before_the_first_piece_closes_the_request(fake_ai):
    url = fake_ai(chat_delay=30)
    waiting = asyncio.create_task(collect(cloudflare(url)))

    async with asyncio.timeout(5):
        while not await open_requests(url):
            await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):  # not ProviderUnavailable
            await waiting
        while await open_requests(url):
            await asyncio.sleep(0.05)


async def test_request_to_cloudflare(scripted):
    url, requests = scripted(200, events(delta("ok")))

    assert await collect(cloudflare(url)) == ["ok"]

    ((path, authorization, body),) = requests
    assert path == "/accounts/account/ai/v1/chat/completions"
    assert authorization == f"Bearer {KEY}"
    assert body == {
        "model": "@cf/google/gemma-4-26b-a4b-it",
        "messages": MESSAGES,
        "stream": True,
        "temperature": 0,
        "max_tokens": 900,
        "chat_template_kwargs": {"enable_thinking": False},
    }


async def test_request_to_another_provider(scripted):
    url, requests = scripted(200, events(delta("ok")))
    settings = cloudflare(
        "http://127.0.0.1:1",
        llm_base_url=f"{url}/v1",
        llm_api_key="other-key",
        llm_model="other-model",
        llm_extra_body={},
    )

    await collect(settings, max_tokens=60)

    ((path, authorization, body),) = requests
    assert (path, authorization) == ("/v1/chat/completions", "Bearer other-key")
    assert set(body) == {"model", "messages", "stream", "temperature", "max_tokens"}
    assert (body["model"], body["max_tokens"]) == ("other-model", 60)


@pytest.mark.parametrize(
    "own_url, own_key, sent",
    [
        (False, "", f"Bearer {KEY}"),
        (False, "other-key", "Bearer other-key"),
        (True, "other-key", "Bearer other-key"),
        (True, "", None),  # the Cloudflare token stays with Cloudflare
    ],
)
async def test_which_key_is_sent(scripted, own_url, own_key, sent):
    url, requests = scripted(200, events(delta("ok")))
    settings = cloudflare(url, llm_base_url=f"{url}/v1" if own_url else "", llm_api_key=own_key)

    await collect(settings)

    ((_, authorization, body),) = requests
    assert authorization == sent
    assert KEY not in json.dumps(body)


async def test_usage_events_and_other_lines_are_skipped(scripted):
    usage = {"prompt_tokens": 7, "completion_tokens": 2}
    body = ": ping\n\n" + events(
        {"choices": [{"delta": {"role": "assistant"}}]},
        delta("a\u2028b"),
        delta(None, "stop"),
        {"choices": [], "usage": usage},
        {"usage": None},
    )
    url, _ = scripted(200, body.replace("\\u2028", "\u2028").replace("\n", "\r\n"))
    seen = {}

    assert await collect(cloudflare(url), usage=seen) == ["a\u2028b"]
    assert seen == usage


async def test_finish_reason_without_done_is_complete(scripted):
    url, _ = scripted(200, events(delta("ok", "stop"), done=False))

    assert await collect(cloudflare(url)) == ["ok"]


@pytest.mark.parametrize(
    "body, length",
    [
        (events(delta(ANSWER), done=False), None),  # ends cleanly, too early
        (events(delta(ANSWER), done=False), 10_000),  # the connection breaks
        (f"data: {ANSWER}\n\n", None),
        (f'data: ["{ANSWER}"]\n\n', None),
    ],
)
async def test_cut_or_broken_stream_is_unavailable(scripted, caplog, body, length):
    url, _ = scripted(200, body, length)

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(url))

    assert_private(error.value, caplog)


async def test_cut_by_the_fake(fake_ai):
    pieces = []
    url = fake_ai(cut=True, chat_answer="one two three four five six")

    with pytest.raises(ProviderUnavailable):
        async for piece in llm.stream_chat(MESSAGES, cloudflare(url)):
            pieces.append(piece)

    assert pieces == ["one two three "]


async def test_too_long_between_pieces_is_unavailable(fake_ai, monkeypatch, caplog):
    monkeypatch.setattr(llm, "PIECE_SECONDS", 0.2)

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(fake_ai(piece_delay=2, chat_answer=ANSWER)))

    assert logged(caplog) == [("WARNING", "model request failed: ReadTimeout")]
    assert_private(error.value, caplog)


async def test_too_long_as_a_whole_is_unavailable(fake_ai, monkeypatch, caplog):
    # far longer than connecting takes on a busy computer, far shorter than the answer's 15 s
    monkeypatch.setattr(llm, "ANSWER_SECONDS", 3)
    url = fake_ai(piece_delay=0.5, chat_answer="secret-answer " * 90)
    pieces = []

    with pytest.raises(ProviderUnavailable) as error:
        async for piece in llm.stream_chat(MESSAGES, cloudflare(url)):
            pieces.append(piece)

    assert 0 < len(pieces) < 30
    assert logged(caplog) == [("WARNING", "model answer took too long")]
    assert_private(error.value, caplog)


@pytest.fixture
def trickle():
    """`trickle(status)` replies a byte at a time, never ending a line, for up to 20 s."""
    servers = []

    def start(status):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(status)
                self.end_headers()
                try:
                    for _ in range(400):
                        self.wfile.write(b"x")
                        time.sleep(0.05)
                except ConnectionError:  # the client left
                    pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [200, 500])
async def test_a_trickle_without_line_breaks_ends_at_the_deadline(
    trickle, monkeypatch, caplog, status
):
    monkeypatch.setattr(llm, "ANSWER_SECONDS", 1)

    with pytest.raises(ProviderUnavailable):
        async with asyncio.timeout(10):
            await collect(cloudflare(trickle(status)))

    assert logged(caplog) == [("WARNING", "model answer took too long")]


async def test_a_slow_consumer_loses_nothing(scripted, monkeypatch):
    monkeypatch.setattr(llm, "ANSWER_SECONDS", 2)
    # more than one read takes, so some is still unread when the consumer comes back
    url, _ = scripted(200, events(*[delta("x" * 1000)] * 300))
    pieces = []

    async for piece in llm.stream_chat(MESSAGES, cloudflare(url)):
        if not pieces:
            await asyncio.sleep(2.5)
        pieces.append(piece)

    assert len(pieces) == 300


async def test_fake_chat_status(fake_ai):
    with pytest.raises(ProviderUnavailable):
        await collect(cloudflare(fake_ai(chat_status=429)))


async def test_no_connection_is_unavailable(caplog):
    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare("http://127.0.0.1:1"))

    assert_private(error.value, caplog)


async def test_key_with_a_newline_is_not_leaked(scripted, caplog):
    url, _ = scripted(200, events(delta("ok")))

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(url, llm_api_key=f"{KEY}\nx"))

    assert_private(error.value, caplog)


@pytest.mark.parametrize(
    "status, level",
    [(401, "ERROR"), (403, "ERROR"), (408, None), (410, "ERROR"), (429, None), (500, None)],
)
async def test_refusals_are_unavailable(scripted, caplog, status, level):
    echo = f"{KEY} {QUESTION} {ANSWER}"
    url, requests = scripted(status, json.dumps({"errors": [{"code": 1, "message": echo}]}))

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(url))

    assert len(requests) == 1
    assert [name for name, _ in logged(caplog)] == ([level] if level else [])
    assert ("the model has been retired" in caplog.text) == (status == 410)
    assert_private(error.value, caplog)


async def test_other_status_is_an_ordinary_error(scripted, caplog):
    echo = f"{KEY} {QUESTION} {ANSWER}"
    url, _ = scripted(400, json.dumps({"errors": [{"code": 5006, "message": echo}]}))

    with pytest.raises(RuntimeError, match="400.*5006") as error:
        await collect(cloudflare(url))

    assert not isinstance(error.value, ProviderUnavailable)
    assert_private(error.value, caplog)


@pytest.mark.parametrize(
    "body",
    [
        events(delta(ANSWER), {"error": {"message": KEY}, **delta("", "error")}),
        events(delta(ANSWER), {"error": {"message": KEY}}),
        events(delta(ANSWER), delta("", "error")),
    ],
)
async def test_error_inside_the_stream_is_unavailable(scripted, caplog, body):
    url, _ = scripted(200, body)

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(url))

    assert logged(caplog) == [("WARNING", "model sent an error in its stream")]
    assert_private(error.value, caplog)


async def test_unreadable_event_is_logged(scripted, caplog):
    url, _ = scripted(200, f"data: {ANSWER}\n\n")

    with pytest.raises(ProviderUnavailable):
        await collect(cloudflare(url))

    assert logged(caplog) == [("WARNING", "model sent an event that can't be read")]


@pytest.mark.parametrize(
    "finish_reason, named",
    [
        ("stop", "stop"),
        ("length", "length"),
        ("content_filter", "content_filter"),
        (KEY, "other"),
        (None, "other"),
    ],
)
async def test_answer_without_text_is_unavailable(scripted, caplog, finish_reason, named):
    url, _ = scripted(200, events(delta("", finish_reason)))

    with pytest.raises(ProviderUnavailable) as error:
        await collect(cloudflare(url))

    assert logged(caplog) == [("WARNING", f"model answered no text, finish_reason {named}")]
    assert_private(error.value, caplog)


@pytest.mark.parametrize("done", [True, False])
@pytest.mark.parametrize("reason", ["length", "content_filter"])
async def test_an_answer_that_is_cut_off_raises_after_its_text(scripted, caplog, reason, done):
    url, _ = scripted(200, events(delta(ANSWER), delta("", reason), done=done))
    pieces = []

    with pytest.raises(llm.AnswerCut) as error:
        async for piece in llm.stream_chat(MESSAGES, cloudflare(url)):
            pieces.append(piece)

    assert pieces == [ANSWER]
    assert logged(caplog) == [("WARNING", f"model answer cut off, finish_reason {reason}")]
    assert_private(error.value, caplog)


@pytest.mark.parametrize("reason", ["stop", "eos", None])
async def test_any_other_end_is_a_complete_answer(scripted, reason):
    url, _ = scripted(200, events(delta(ANSWER, reason)))

    assert await collect(cloudflare(url)) == [ANSWER]


@pytest.mark.parametrize(
    "code, shown",
    [
        ("model_not-found_2", "['model_not-found_2']"),
        (1234, "[1234]"),
        ("secret-question about capex?", "[]"),
        ("x" * 65, "[]"),
        ({"a": ANSWER}, "[]"),
        (None, "[]"),
    ],
)
async def test_openai_error_code(scripted, caplog, code, shown):
    body = {"error": {"code": code, "type": QUESTION, "message": f"{KEY} {ANSWER}"}}
    url, _ = scripted(404, json.dumps(body))

    with pytest.raises(RuntimeError) as error:
        await collect(cloudflare(url))

    assert str(error.value) == f"the model answered 404, error codes {shown}"
    assert_private(error.value, caplog)
