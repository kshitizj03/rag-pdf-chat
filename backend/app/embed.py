"""Passages to vectors, in process or on Cloudflare Workers AI. Both give the same vectors."""

import asyncio
import logging
from functools import lru_cache

import httpx

from app.config import Settings

BATCH_SIZE = 100  # Cloudflare's limit per request
TIMEOUT_SECONDS = 30  # without any data
BATCH_SECONDS = 60  # for a whole batch, retries included
RETRY_DELAYS = (0.5, 1)  # for 5xx only

logger = logging.getLogger(__name__)


class ProviderUnavailable(Exception):
    """Not now: quota reached, token refused, timeout, no connection or 5xx. Try again later."""


async def embed(texts: list[str], settings: Settings) -> list[list[float]]:
    if not texts:
        return []
    if settings.embed_backend == "local":
        return await asyncio.to_thread(_embed_local, texts)
    url = (
        f"{settings.cloudflare_base_url}/accounts/{settings.cloudflare_account_id}"
        "/ai/run/@cf/baai/bge-small-en-v1.5"
    )
    headers = {"Authorization": f"Bearer {settings.cloudflare_api_token}"}
    vectors = []
    async with httpx.AsyncClient(headers=headers, timeout=TIMEOUT_SECONDS) as client:
        for start in range(0, len(texts), BATCH_SIZE):
            vectors += await _embed_batch(client, url, texts[start : start + BATCH_SIZE])
    return vectors


@lru_cache
def _local_model():
    from fastembed import TextEmbedding  # not installed on the live host

    return TextEmbedding("BAAI/bge-small-en-v1.5")


def _embed_local(texts: list[str]) -> list[list[float]]:
    return [vector.tolist() for vector in _local_model().embed(texts)]


async def _embed_batch(client: httpx.AsyncClient, url: str, texts: list[str]) -> list[list[float]]:
    # the default pooling is "mean", which does not match the local model
    body = {"text": texts, "pooling": "cls"}
    try:
        # httpx's timeout starts again with every byte, so a trickled reply would never end
        async with asyncio.timeout(BATCH_SECONDS):
            response = await client.post(url, json=body)
            for delay in RETRY_DELAYS:
                if not response.is_server_error:
                    break
                await asyncio.sleep(delay)
                response = await client.post(url, json=body)
    except TimeoutError:
        logger.warning("Cloudflare request took too long")
        raise ProviderUnavailable("Cloudflare took too long") from None
    except httpx.TransportError as error:
        # `from None`: httpx quotes an illegal header value, which would be the token
        logger.warning("Cloudflare request failed: %s", type(error).__name__)
        raise ProviderUnavailable(f"Cloudflare: {type(error).__name__}") from None

    status = response.status_code
    if status in (401, 403):
        # the operator's problem, it must not fail a visitor's document
        logger.error("Cloudflare refused the API token (%s)", status)
    if status in (401, 403, 408, 429) or response.is_server_error:
        raise ProviderUnavailable(f"Cloudflare answered {status}")
    if status != 200:
        # codes only: a message from outside could repeat what we sent, token included
        raise RuntimeError(f"Cloudflare answered {status}, error codes {_error_codes(response)}")

    vectors = (response.json().get("result") or {}).get("data") or []
    if len(vectors) != len(texts) or any(len(vector) != 384 for vector in vectors):
        raise ValueError(f"Cloudflare did not return {len(texts)} vectors of 384 numbers")
    return vectors


def _error_codes(response: httpx.Response) -> list:
    try:
        return [error.get("code") for error in response.json()["errors"]]
    except (ValueError, LookupError, TypeError, AttributeError):  # not Cloudflare's shape
        return []
