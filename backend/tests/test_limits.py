import asyncio

import pytest
from starlette.requests import Request

from tests.test_documents import count, upload


async def test_third_upload_today_is_refused(client, visitor, pool):
    headers, _ = await visitor()
    assert [(await upload(client, headers)).status_code for _ in range(2)] == [202, 202]

    response = await upload(client, headers)

    assert response.status_code == 429
    assert "You have" in response.json()["detail"]
    assert set(response.json()) == {"detail", "request_id"}
    assert await count(pool, "documents") == 2
    assert await count(pool, "usage_events WHERE kind = 'upload'") == 2


async def test_deleting_does_not_give_the_upload_back(client, visitor):
    headers, _ = await visitor()
    for _ in range(2):
        document_id = (await upload(client, headers)).json()["id"]
        await client.delete(f"/api/documents/{document_id}", headers=headers)

    assert (await upload(client, headers)).status_code == 429


async def test_new_token_same_ip_hits_ip_limit(client, visitor):
    for _ in range(2):
        headers, _ = await visitor()
        for _ in range(2):
            assert (await upload(client, headers)).status_code == 202
    headers, _ = await visitor()

    response = await upload(client, headers)

    assert response.status_code == 429
    assert "network" in response.json()["detail"]


async def test_site_limit(make_client, visitor):
    client = await make_client(uploads_per_day=1)
    headers, _ = await visitor()
    assert (await upload(client, headers)).status_code == 202
    headers, _ = await visitor()

    response = await upload(client, headers)

    assert response.status_code == 429
    assert "demo" in response.json()["detail"]


async def test_zero_means_no_limit_but_usage_is_recorded(make_client, visitor, pool):
    client = await make_client(uploads_per_visitor=0, uploads_per_ip=0, uploads_per_day=0)
    headers, _ = await visitor()

    assert [(await upload(client, headers)).status_code for _ in range(5)] == [202] * 5
    assert await count(pool, "usage_events WHERE kind = 'upload'") == 5


async def test_new_visitors_are_limited_per_address(make_client, pool):
    client = await make_client(visitors_per_ip=2, client_ip_header="cf-connecting-ip")

    async def new_visitor(ip):
        return await client.post("/api/visitors", headers={"CF-Connecting-IP": ip})

    assert [(await new_visitor("1.1.1.1")).status_code for _ in range(2)] == [201, 201]
    refused = await new_visitor("1.1.1.1")

    assert refused.status_code == 429
    assert "network" in refused.json()["detail"]
    assert (await new_visitor("2.2.2.2")).status_code == 201
    assert await count(pool, "visitors") == 3


async def test_yesterdays_uploads_do_not_count(client, visitor, pool):
    headers, _ = await visitor()
    for _ in range(2):
        await upload(client, headers)
    async with pool.connection() as conn:
        await conn.execute("UPDATE usage_events SET created_at = now() - interval '25 hours'")

    assert (await upload(client, headers)).status_code == 202


async def test_limit_holds_when_requests_arrive_together(client, visitor, pool):
    headers, _ = await visitor()

    responses = await asyncio.gather(*(upload(client, headers) for _ in range(10)))

    assert sorted(r.status_code for r in responses) == [202] * 2 + [429] * 8
    assert await count(pool, "documents") == 2


async def test_forged_ip_header_is_ignored(client, visitor, pool):
    headers, _ = await visitor()
    for forged in ("1.1.1.1", "2.2.2.2"):
        await upload(client, headers | {"X-Forwarded-For": forged})

    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT DISTINCT ip_hash FROM usage_events")
        hashes = await cursor.fetchall()

    assert len(hashes) == 1
    assert len(hashes[0][0]) == 32
    assert b"127.0.0.1" not in hashes[0][0]


@pytest.mark.parametrize(
    "header,value,expected",
    [
        ("", "9.9.9.9", "10.0.0.1"),
        ("cf-connecting-ip", "9.9.9.9", "9.9.9.9"),
        ("cf-connecting-ip", "nonsense", "10.0.0.1"),
        ("cf-connecting-ip", "9.9.9.9, 8.8.8.8", "10.0.0.1"),
        ("x-real-ip", "9.9.9.9", "10.0.0.1"),
    ],
)
def test_client_ip(settings, header, value, expected):
    from app.limits import client_ip

    request = Request(
        {
            "type": "http",
            "client": ("10.0.0.1", 1),
            "headers": [(b"cf-connecting-ip", value.encode()), (b"x-forwarded-for", b"7.7.7.7")],
        }
    )

    assert client_ip(request, settings.model_copy(update={"client_ip_header": header})) == expected


async def ip_hashes(pool, *addresses):
    from app.limits import record

    async with pool.connection() as conn:
        for ip in addresses:
            await record(conn, "upload", 1, ip, 0, 0, 0, salt="s")
        cursor = await conn.execute("SELECT ip_hash FROM usage_events ORDER BY id")
        return [row[0] for row in await cursor.fetchall()]


async def test_ipv6_addresses_of_one_48_share_a_limit(pool):
    a, b, c = await ip_hashes(pool, "2001:db8:1:1::1", "2001:db8:1:2::1", "2001:db8:2::1")

    assert a == b != c


async def test_ipv4_client_on_a_dual_stack_socket_is_the_same_client(pool):
    a, b, c = await ip_hashes(pool, "1.2.3.4", "::ffff:1.2.3.4", "::ffff:5.6.7.8")

    assert a == b != c
