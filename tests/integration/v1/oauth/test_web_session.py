import pytest

from src.settings import settings
from src.v1.jwt import create_access_token
from src.v1.services.oauth import web_session

MOBILE = "chauffagistes-mobile"


@pytest.fixture(autouse=True)
def front(monkeypatch):
    monkeypatch.setattr(settings, "login_url", "https://front.example/login")


def _bearer(user, client_id=MOBILE) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.pseudo, client_id=client_id)}"}


async def _code(client, user) -> str:
    response = await client.post("/oauth/web-session", headers=_bearer(user))
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    return (await response.json())["code"]


async def _open(client, code):
    return await client.get(f"/oauth/web-session?code={code}", allow_redirects=False)


@pytest.mark.asyncio
async def test_code_opens_a_web_session_once(client, user):
    code = await _code(client, user)

    first = await _open(client, code)
    assert first.status == 302 and first.headers["Location"] == "https://front.example/"
    assert {"access_token", "refresh_token"} <= set(first.cookies)
    me = await client.get("/me", cookies={"access_token": first.cookies["access_token"].value})
    assert (await me.json())["pseudo"] == user.pseudo

    client.session.cookie_jar.clear()
    second = await _open(client, code)
    assert second.status == 302 and not second.cookies


@pytest.mark.asyncio
async def test_expired_code_opens_nothing(client, user, monkeypatch):
    monkeypatch.setattr(web_session, "WEB_SESSION_CODE_TTL_SECONDS", -1)
    code = await web_session.create_web_session_code(client.app["prisma"], user.id)

    response = await _open(client, code)

    assert response.status == 302 and not response.cookies


@pytest.mark.asyncio
@pytest.mark.parametrize("client_id", [None, "chauffagistes-relay"])
async def test_only_mobile_tokens_get_a_code(client, user, client_id):
    response = await client.post("/oauth/web-session", headers=_bearer(user, client_id))

    assert response.status == 401


@pytest.mark.asyncio
async def test_web_cookie_cannot_get_a_code(client, user):
    cookies = {"access_token": create_access_token(user.id, user.pseudo, client_id=MOBILE)}

    response = await client.post("/oauth/web-session", cookies=cookies)

    assert response.status == 401
