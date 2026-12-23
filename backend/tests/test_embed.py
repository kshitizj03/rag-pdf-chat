import asyncio
import json
import sys
import threading
import traceback
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from app import embed
from app.config import Settings
from tests import test_llm
from tests.fake_ai import vector

TOKEN = "secret-token-123"
trickle = test_llm.trickle  # its fixture, for the replies that never end


def cloudflare(base_url, token=TOKEN):
    return Settings(
        database_url="unused",
        embed_backend="cloudflare",
        cloudflare_base_url=base_url,
        cloudflare_account_id="account",
        cloudflare_api_token=token,
    )


@pytest.fixture
def scripted():
    """A server that misbehaves: `scripted((status, body), ...)`, the last reply repeats."""
    servers = []

    def start(*replies):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                status, body = replies[min(len(requests), len(replies) - 1)]
                requests.append(self.path)
                content = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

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


def ok(*vectors):
    return 200, {"result": {"data": list(vectors)}, "success": True}


async def test_order_and_size_across_batches(fake_ai):
    texts = [f"passage {i}" for i in range(250)]

    vectors = await embed.embed(texts, cloudflare(fake_ai(fail_after=3)))

    assert vectors == [vector(text) for text in texts]
    assert {len(v) for v in vectors} == {384}
    with pytest.raises(embed.ProviderUnavailable):  # so it took exactly 3 requests
        await embed.embed(texts, cloudflare(fake_ai(fail_after=2)))


async def test_empty_list_makes_no_request(scripted):
    url, requests = scripted(ok())

    assert await embed.embed([], cloudflare(url)) == []
    assert requests == []


async def test_quota_raises_provider_unavailable(fake_ai):
    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(fake_ai(fail_after=0)))


async def test_timeout_raises_provider_unavailable(fake_ai, monkeypatch):
    monkeypatch.setattr(embed, "TIMEOUT_SECONDS", 0.1)

    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(fake_ai(delay=1)))


async def test_a_reply_that_trickles_ends_at_the_batch_limit(trickle, monkeypatch, caplog):
    monkeypatch.setattr(embed, "BATCH_SECONDS", 1)

    with pytest.raises(embed.ProviderUnavailable):
        async with asyncio.timeout(10):
            await embed.embed(["a"], cloudflare(trickle(200)))

    logged = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.embed"]
    assert logged == [("WARNING", "Cloudflare request took too long")]


async def test_the_batch_limit_covers_the_retries(scripted, monkeypatch, caplog):
    monkeypatch.setattr(embed, "BATCH_SECONDS", 1)
    monkeypatch.setattr(embed, "RETRY_DELAYS", (0.1, 5))
    url, requests = scripted((500, {}))

    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(url))

    assert len(requests) == 2
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.embed"]
    assert logged == [("WARNING", "Cloudflare request took too long")]


async def test_no_connection_raises_provider_unavailable():
    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare("http://127.0.0.1:1"))


async def test_5xx_is_retried_twice(scripted):
    url, requests = scripted((500, {}), (503, {}), ok([0.0] * 384))
    assert await embed.embed(["a"], cloudflare(url)) == [[0.0] * 384]
    assert len(requests) == 3

    url, requests = scripted((500, {}))
    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(url))
    assert len(requests) == 3


async def test_408_raises_provider_unavailable(scripted, caplog):
    # Cloudflare's "timeout" (3007) and "aborted" (3008)
    url, requests = scripted((408, {"errors": [{"code": 3007, "message": "Timeout"}]}))

    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(url))

    assert len(requests) == 1
    assert [record for record in caplog.records if record.name == "app.embed"] == []


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_token_is_unavailable_and_logged(scripted, caplog, status):
    url, requests = scripted((status, {"errors": [{"code": 10000, "message": "no"}]}))

    with pytest.raises(embed.ProviderUnavailable):
        await embed.embed(["a"], cloudflare(url))

    assert len(requests) == 1
    levels = [record.levelname for record in caplog.records if record.name == "app.embed"]
    assert levels == ["ERROR"]


async def test_other_4xx_is_an_ordinary_error(scripted):
    url, requests = scripted((400, {"errors": [{"code": 5006, "message": "bad input"}]}))

    with pytest.raises(RuntimeError, match="400.*5006") as error:
        await embed.embed(["a"], cloudflare(url))

    assert not isinstance(error.value, embed.ProviderUnavailable)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "reply",
    [
        ok([0.0] * 383, [0.0] * 384),  # one too short
        ok([0.0] * 384),  # one missing
        (200, {"result": None, "success": True}),
    ],
)
async def test_wrong_shape_is_an_error(scripted, reply):
    url, _ = scripted(reply)

    with pytest.raises(ValueError):
        await embed.embed(["a", "b"], cloudflare(url))


@pytest.mark.parametrize("status", [200, 400, 401, 429, 500])
async def test_token_never_in_error_text(scripted, caplog, status):
    # a server that echoes the token back must not get it into our errors or logs
    url, _ = scripted((status, {"errors": [{"code": 1, "message": TOKEN}]}))

    with pytest.raises(Exception) as error:
        await embed.embed(["a"], cloudflare(url))

    assert TOKEN not in "".join(traceback.format_exception(error.value)) + caplog.text


async def test_token_with_a_newline_is_not_leaked(scripted, caplog):
    # httpx quotes an illegal header value in its error, a pasted newline would do that
    url, _ = scripted((429, {}))

    with pytest.raises(embed.ProviderUnavailable) as error:
        await embed.embed(["a"], cloudflare(url, token=f"{TOKEN}\nx"))

    assert TOKEN not in "".join(traceback.format_exception(error.value)) + caplog.text
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.embed"]
    assert logged == [("WARNING", "Cloudflare request failed: LocalProtocolError")]


async def test_local_backend_uses_fastembed(monkeypatch):
    class Model:
        def __init__(self, name):
            assert name == "BAAI/bge-small-en-v1.5"

        def embed(self, texts):
            return (array("f", [len(text)]) for text in texts)

    monkeypatch.setitem(sys.modules, "fastembed", SimpleNamespace(TextEmbedding=Model))
    embed._local_model.cache_clear()

    try:
        assert await embed.embed(["a", "bbb"], Settings(database_url="unused")) == [[1.0], [3.0]]
    finally:
        embed._local_model.cache_clear()
