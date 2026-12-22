import httpx

from app.main import create_app


async def test_health(client):
    r = await client.get("/api/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})


async def test_unexpected_error_hides_details(settings, caplog):
    app = create_app(settings)

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret detail")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/boom", headers={"Origin": settings.site_origin})

    assert r.status_code == 500
    assert "secret detail" not in r.text and r.json()["request_id"]
    assert r.json()["request_id"] in caplog.text
    # without this header the browser cannot read the message or the request ID
    assert r.headers["access-control-allow-origin"] == settings.site_origin


async def test_other_errors_have_the_same_shape(client):
    r = await client.get("/nothing-here", headers={"Origin": "http://elsewhere.example"})
    assert r.status_code == 404
    assert r.json().keys() == {"detail", "request_id"}
    assert "access-control-allow-origin" not in r.headers
