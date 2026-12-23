"""Answers a question: limits, search, then the model's answer, checked while it streams."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, suppress
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from psycopg import AsyncConnection
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    TypeAdapter,
)

from app.citations import Checker
from app.config import Settings
from app.embed import ProviderUnavailable, embed
from app.limits import TimedBody, client_ip, record
from app.llm import (
    HISTORY_TURNS,
    AnswerCut,
    answer_messages,
    rewrite_messages,
    stream_chat,
)
from app.logs import describe
from app.search import Hit, search
from app.visitors import current_visitor, leaving, visible_documents

REWRITE_SECONDS = 20  # it runs to its end even if the visitor leaves
STREAM_SECONDS = 120  # the model has 90 of them, not counting the time a slow visitor takes
LAST_EVENT_SECONDS = 10  # on top, for the `error` event to reach a visitor who still reads
MAX_BODY_BYTES = 256 * 1024  # more than the longest valid request
UNAVAILABLE = "The answer model isn't available right now. Try again later."
CUT_OFF = "The answer was cut off before its end. Ask again, or ask for less at once."
NOT_SET_UP = "No answer model is set up. See the README."

log = logging.getLogger(__name__)
router = APIRouter(route_class=TimedBody)

# Postgres takes neither NULs nor lone surrogates. Pydantic refuses the latter in a string with
# constraints, which must come first: after a validator they are checked differently.
_without_nul = BeforeValidator(lambda v: v.replace("\0", "") if isinstance(v, str) else v)
Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500), _without_nul
]
Answer = Annotated[
    str, StringConstraints(max_length=10_000), _without_nul, AfterValidator(lambda v: v[:1000])
]


class Turn(BaseModel):
    question: Question
    answer: Answer


class Ask(BaseModel):
    question: Question
    history: list[Turn] = Field([], max_length=HISTORY_TURNS)
    document_ids: list[UUID] | None = Field(None, max_length=1000)


class _EventStream(StreamingResponse):
    media_type = "text/event-stream"

    async def __call__(self, scope, receive, send):
        # Sending waits for a visitor who doesn't read, so it has a time limit. Closed here,
        # because a stream that is interrupted while sending is otherwise left to the garbage
        # collector, with its model request open.
        with suppress(TimeoutError):
            async with (
                aclosing(self.body_iterator),
                asyncio.timeout(STREAM_SECONDS + LAST_EVENT_SECONDS),
            ):
                await super().__call__(scope, receive, send)


@router.post("/api/questions", max_body_size=MAX_BODY_BYTES)
async def ask(request: Request, body: Ask, visitor_id: int = Depends(current_visitor)):
    settings, pool = request.app.state.settings, request.app.state.pool
    if not _is_set_up(settings):
        log.error("no question can be answered: the values for a model are missing")
        raise HTTPException(503, NOT_SET_UP)
    started = time.monotonic()
    async with pool.connection() as conn, conn.transaction():
        ready = await _ready_documents(conn, visitor_id, body.document_ids)
        ip = client_ip(request, settings)
        await _count(conn, visitor_id, ip, 2 if body.history else 1, settings)
    request.app.state.pages.warm()  # the answer's first source is opened next

    # no connection is held while a model works: the pool has only 5
    async with leaving(request) as has_left:
        rewriting = time.monotonic()
        question = await _standalone(body, settings) if body.history else body.question
        if has_left():
            raise HTTPException(499, "The visitor left.")
        embedding = time.monotonic()
        try:
            [vector] = await embed([question], settings)
        except ProviderUnavailable as error:
            log.warning("question not embedded: %s", error)
            raise HTTPException(503, UNAVAILABLE) from None
        searching = time.monotonic()
        async with pool.connection() as conn:
            # asked again: one may have been deleted or have expired by now
            visible = await visible_documents(conn, visitor_id, only=ready, ready_only=True)
            if not visible:
                raise HTTPException(404, "No such document.")
            hits = await search(conn, visible, question, vector)
        if has_left():
            raise HTTPException(499, "The visitor left.")
    ms = {
        "rewrite": _ms(rewriting, embedding) if body.history else 0,
        "embed": _ms(embedding, searching),
        "search": _ms(searching),
    }
    typed = "\n".join([*(turn.question for turn in body.history), body.question])
    return _EventStream(
        _answer(question, typed, hits, ms, started, settings),
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _is_set_up(settings: Settings) -> bool:
    """Whether both models have the values they need, so that no question is sent for nothing."""
    account, token = settings.cloudflare_account_id, settings.cloudflare_api_token
    answers = settings.llm_base_url or (account and (settings.llm_api_key or token))
    return bool(answers and (settings.embed_backend == "local" or (account and token)))


async def _ready_documents(
    conn: AsyncConnection, visitor_id: int, picked: list[UUID] | None
) -> list[UUID]:
    if picked is not None:
        visible = await visible_documents(conn, visitor_id, only=picked)
        if len(visible) < len(set(picked)):
            raise HTTPException(404, "No such document.")
    ready = await visible_documents(conn, visitor_id, only=picked, ready_only=True)
    if not ready:
        raise HTTPException(409, "No documents are ready to search.")
    return ready


async def _count(
    conn: AsyncConnection, visitor_id: int, ip: str, model_calls: int, settings: Settings
) -> None:
    """Call it in a transaction: a refusal then undoes what was counted before it."""
    per_visitor, per_ip = settings.questions_per_visitor, settings.questions_per_ip
    salt = settings.ip_salt
    await record(conn, "question", visitor_id, ip, per_visitor, per_ip, 0, salt=salt)
    for _ in range(model_calls):
        per_day = settings.model_calls_per_day
        await record(conn, "model_call", visitor_id, ip, 0, 0, per_day, salt=salt)


async def _standalone(body: Ask, settings: Settings) -> str:
    """The follow-up rewritten to make sense alone, or as it was asked if that doesn't work."""
    messages = rewrite_messages(body.question, [turn.model_dump() for turn in body.history])
    try:
        async with (
            asyncio.timeout(REWRITE_SECONDS),
            aclosing(stream_chat(messages, settings, max_tokens=300)) as pieces,
        ):
            text = "".join([piece async for piece in pieces])
        return TypeAdapter(Question).validate_python(text)
    except Exception as error:  # if the model is really away, the answer says so
        log.warning("question not rewritten: %s", describe(error))
        return body.question


async def _answer(
    question: str,
    typed: str,
    hits: list[Hit],
    ms: dict[str, int],
    started: float,
    settings: Settings,
) -> AsyncIterator[str]:
    """`typed` is what the visitor wrote: a number that only the rewrite has proves nothing."""
    request_id = str(uuid4())
    outcome = "stopped early"  # unless something below says otherwise
    usage, times = {}, {}
    time_is_up = time.monotonic() + STREAM_SECONDS
    try:
        found = [
            {
                "document_id": hit.document_id,
                "filename": hit.filename,
                "page": hit.page,
                "vector_rank": hit.vector_rank,
                "keyword_rank": hit.keyword_rank,
            }
            for hit in hits
        ]
        yield _event("trace", question=question, hits=found, ms=ms)
        checker = Checker(typed, hits)
        messages = answer_messages(question, hits)
        async with aclosing(stream_chat(messages, settings, usage=usage)) as pieces:
            async for piece in pieces:
                if time.monotonic() >= time_is_up:
                    raise ProviderUnavailable("time limit reached")
                times.setdefault("first_token", _ms(started))
                for event in checker.feed(piece):
                    yield _event(**event)
        *events, done = checker.finish()
        for event in events:
            yield _event(**event)
        times["total"] = _ms(started)
        outcome = "answered"
        yield _event(**done, ms=times)
    except AnswerCut:
        outcome = "cut off"
        yield _event("error", detail=CUT_OFF, request_id=request_id)
    except ProviderUnavailable as error:
        outcome = f"unavailable ({error})"
        yield _event("error", detail=UNAVAILABLE, request_id=request_id)
    except Exception as error:
        outcome = "failed"
        log.error("question %s: %s", request_id, describe(error))
        yield _event("error", detail="Something went wrong on our side.", request_id=request_id)
    finally:
        if outcome == "stopped early" and time.monotonic() >= time_is_up:
            outcome += " (time limit reached)"
        # the provider sends the counts, so they could be anything
        tokens = [usage.get(name) for name in ("prompt_tokens", "completion_tokens")]
        times["total"] = _ms(started)
        log.info(
            "question %s %s: %s prompt and %s answer tokens, ms: %s",
            request_id,
            outcome,
            *(count if type(count) is int else None for count in tokens),
            ", ".join(f"{name} {value}" for name, value in (ms | times).items()),
        )


def _event(type: str, **data) -> str:
    # json.dumps escapes everything but ASCII, so no text can break the framing
    return f"event: {type}\ndata: {json.dumps(data, default=str)}\n\n"


def _ms(since: float, until: float | None = None) -> int:
    return round(((until or time.monotonic()) - since) * 1000)
