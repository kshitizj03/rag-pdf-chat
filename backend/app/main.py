import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.config import Settings, get_settings
from app.db import migrate, open_pool
from app.documents import router as documents_router
from app.logs import describe, set_up_logging
from app.pages import Pages
from app.pages import router as pages_router
from app.questions import router as questions_router
from app.visitors import router as visitors_router

HEALTH_SECONDS = 4

log = logging.getLogger("app")


def _error(request: Request, status: int, detail: str, headers=None, exc=None) -> JSONResponse:
    request_id = str(uuid4())
    log.log(
        logging.ERROR if status >= 500 else logging.WARNING,
        "request %s: %s %s returned %s%s",
        request_id,
        request.method,
        request.url.path,
        status,
        f": {describe(exc)}" if exc else "",
    )
    return JSONResponse({"detail": detail, "request_id": request_id}, status, headers)


def create_app(settings: Settings | None = None) -> FastAPI:
    set_up_logging()
    settings = settings or get_settings()
    pool = open_pool(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with pool:
            await migrate(pool)
            app.state.pages = Pages(settings.pdf_timeout_seconds)
            try:
                yield
            finally:
                await app.state.pages.close()

    app = FastAPI(lifespan=lifespan)
    app.state.pool = pool
    app.state.settings = settings
    app.include_router(visitors_router)
    app.include_router(documents_router)
    app.include_router(pages_router)
    app.include_router(questions_router)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return _error(request, exc.status_code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return _error(request, 422, "The request is not valid.")

    # A middleware, not an exception handler: a handler for Exception runs outside CORS,
    # so the browser could not read its response.
    @app.middleware("http")
    async def unexpected_error(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception as exc:
            return _error(request, 500, "Something went wrong on our side.", exc=exc)

    # added last, so it is the outermost middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.site_origin],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health():
        async def query() -> bool:
            # caught here: after a timeout nobody waits for the result any more
            try:
                async with pool.connection() as conn:
                    await conn.execute("SELECT 1")
            except psycopg.Error:
                return False
            return True

        try:
            # shielded: psycopg takes up to 10 s to give up a query when it is cancelled
            answers = await asyncio.wait_for(asyncio.shield(query()), HEALTH_SECONDS)
        except TimeoutError:
            answers = False
        if not answers:
            raise HTTPException(503, "The database can't be reached.")
        return {"status": "ok"}

    return app
