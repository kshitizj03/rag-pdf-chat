import asyncio
import hmac
from ipaddress import IPv6Address, ip_address
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from psycopg import AsyncConnection

from app.config import Settings

# for a request with a JSON body. An upload has its own time
BODY_SECONDS = 20

_MESSAGES = {
    "visitor": "You have reached your daily limit. Try again tomorrow.",
    "ip": "Your network has reached its daily limit. Try again tomorrow.",
    "site": "This demo has reached its daily limit. Try again tomorrow.",
}


class LimitReached(HTTPException):
    def __init__(self, scope: Literal["visitor", "ip", "site"]):
        super().__init__(429, _MESSAGES[scope])
        self.scope = scope


def client_ip(request: Request, settings: Settings) -> str:
    """The socket address, or the configured header's if that is an address.

    Only name a header that the proxy in front always overwrites: a client can send any other.
    """
    if settings.client_ip_header:
        value = request.headers.get(settings.client_ip_header, "")
        try:
            ip_address(value)
            return value
        except ValueError:
            pass
    return request.client.host if request.client else ""


class TimedBody(APIRoute):
    """FastAPI reads a body before it looks at the token, and would wait for the rest of it forever.
    A few dozen such requests take all the connections."""

    def get_route_handler(self):
        handle = super().get_route_handler()
        if not self.body_field:
            return handle

        async def timed(request: Request):
            end = asyncio.get_running_loop().time() + BODY_SECONDS
            arrived = False

            async def receive():
                nonlocal arrived
                # afterwards the only news is that the visitor has hung up, which may take long
                if arrived:
                    return await request.receive()
                try:
                    async with asyncio.timeout_at(end):
                        message = await request.receive()
                except TimeoutError:
                    # closed, because the rest may still be on its way
                    detail = "The request took too long to arrive."
                    raise HTTPException(408, detail, {"Connection": "close"}) from None
                arrived = not message.get("more_body")
                return message

            return await handle(Request(request.scope, receive))

        return timed


def _ip_hash(ip: str, salt: str) -> bytes:
    try:
        address = ip_address(ip)
    except ValueError:
        pass
    else:
        if isinstance(address, IPv6Address):
            # one client can hold a whole /48, but a mapped IPv4 address is a single client
            address = address.ipv4_mapped or IPv6Address(int(address) >> 80 << 80)
        ip = str(address)
    return hmac.digest(salt.encode(), ip.encode(), "sha256")


async def record(
    conn: AsyncConnection,
    kind: str,
    visitor_id: int | None,
    ip: str,
    per_visitor: int,
    per_ip: int,
    per_site: int,
    *,
    salt: str,
) -> None:
    """Count one use of `kind`, or raise LimitReached. A limit of 0 is no limit.

    Call it inside the transaction that does the work, so that both happen or neither.
    """
    ip_hash = _ip_hash(ip, salt)
    async with conn.transaction():
        # held until the transaction ends, so nothing is counted between a count and its insert
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('limit:' || %s::text))", [kind])
        cursor = await conn.execute(
            "SELECT count(*) FILTER (WHERE visitor_id = %s),"
            " count(*) FILTER (WHERE ip_hash = %s), count(*)"
            " FROM usage_events WHERE kind = %s AND created_at > now() - interval '24 hours'",
            [visitor_id, ip_hash, kind],
        )
        used = await cursor.fetchone()
        for scope, count, limit in zip(
            _MESSAGES, used, (per_visitor, per_ip, per_site), strict=True
        ):
            if limit and count >= limit:
                raise LimitReached(scope)
        await conn.execute(
            "INSERT INTO usage_events (visitor_id, ip_hash, kind) VALUES (%s, %s, %s)",
            [visitor_id, ip_hash, kind],
        )
