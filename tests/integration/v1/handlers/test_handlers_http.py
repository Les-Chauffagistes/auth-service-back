"""Comportement HTTP des handlers web : filet de sécurité pour la séparation handler / service."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from ecdsa import SECP256k1, SigningKey
from ecdsa.util import sigencode_der

from src.v1.handlers import lightning
from src.v1.jwt import create_access_token, create_refresh_token, decode_onboarding_token
from src.v1.services.discord.login import DiscordOAuthError, encode_state
from src.v1.services.lightning.exchange import create_exchange_code, create_onboarding_code

DISCORD = "src.v1.services.discord.login"


def _cookies(user) -> dict:
    return {"access_token": create_access_token(user.id, user.pseudo)}


def _name() -> str:
    return f"http-{uuid4().hex[:12]}"


def _assert_session(response):
    assert response.cookies["access_token"].value
    assert response.cookies["refresh_token"].value


async def _delete_username(prisma, username):
    account = await prisma.password_users.find_first(where={"username": username})
    if account is not None:
        await prisma.users.delete(where={"id": account.user_id})


def _fake_discord(monkeypatch, discord_id, username):
    async def token(_code):
        return "token"

    async def identity(_token):
        return {"id": discord_id, "username": username}

    monkeypatch.setattr(f"{DISCORD}._fetch_discord_token", token)
    monkeypatch.setattr(f"{DISCORD}._fetch_discord_identity", identity)


def _wallet():
    signing_key = SigningKey.generate(curve=SECP256k1)
    key = signing_key.get_verifying_key().to_string("compressed").hex()
    return signing_key, key


def _sign(signing_key, k1):
    return signing_key.sign_digest(bytes.fromhex(k1), sigencode=sigencode_der).hex()


async def _challenge(client, **kwargs) -> str:
    response = await client.get("/lightning/challenge", **kwargs)
    assert response.status == 200
    return (await response.json())["k1"]


# --- Identifiants -------------------------------------------------------------------------------

async def test_login_or_register(client, prisma_client):
    username = _name()
    payload = {"username": username, "password": "secret"}
    try:
        for _ in range(2):  # inscription puis connexion
            response = await client.post("/login-or-register", json=payload)
            assert response.status == 200
            _assert_session(response)

        wrong = await client.post("/login-or-register", json={**payload, "password": "nope"})
        assert wrong.status == 401
        assert await wrong.json() == {"error": "Unknown user or wrong password"}
        assert await prisma_client.password_users.count(where={"username": username}) == 1
    finally:
        await _delete_username(prisma_client, username)


async def test_link_credentials(client, user, prisma_client):
    payload = {"username": _name(), "password": "secret"}

    assert (await client.post("/credentials/link", json=payload)).status == 401

    linked = await client.post("/credentials/link", json=payload, cookies=_cookies(user))
    assert linked.status == 200
    _assert_session(linked)

    taken = await client.post("/credentials/link", json=payload, cookies=_cookies(user))
    assert (taken.status, await taken.json()) == (409, {"error": "Username already in use"})

    again = await client.post("/credentials/link", json={**payload, "username": _name()}, cookies=_cookies(user))
    assert (again.status, await again.json()) == (409, {"error": "Credentials provider already linked"})

    ghost = {"access_token": create_access_token(999999999, "ghost")}
    missing = await client.post("/credentials/link", json=payload, cookies=ghost)
    assert (missing.status, await missing.json()) == (404, {"error": "User not found"})


# --- Discord ------------------------------------------------------------------------------------

async def test_discord_login_validates_flow(client, user):
    assert (await client.get("/discord/login?flow=x")).status == 400
    assert (await client.get("/discord/login?flow=link")).status == 401
    ok = await client.get("/discord/login?flow=link", cookies=_cookies(user), allow_redirects=False)
    assert ok.status == 302
    assert ok.headers["Location"].startswith("https://discord.com/oauth2/authorize?")


@pytest.mark.parametrize(
    "query, status",
    [
        ("error=denied", 400),
        ("state=x", 400),
        ("code=c", 400),
        ("code=c&state=%21%21", 400),
        (f"code=c&state={encode_state({'flow': 'x'})}", 400),
        (f"code=c&state={encode_state({'flow': 'link', 'redirect': '/x'})}", 401),
    ],
)
async def test_discord_callback_rejects_bad_requests(client, query, status):
    assert (await client.get(f"/discord/callback?{query}")).status == status


async def test_discord_callback_login_then_link_conflict(client, user, prisma_client, monkeypatch):
    discord_id = _name()
    _fake_discord(monkeypatch, discord_id, "discord-name")
    state = encode_state({"flow": "login", "redirect": "https://front.example/ok"})
    try:
        response = await client.get(f"/discord/callback?code=c&state={state}", allow_redirects=False)
        assert response.status == 302
        assert response.headers["Location"] == "https://front.example/ok"
        _assert_session(response)

        link = encode_state({"flow": "link", "redirect": "https://front.example/ok"})
        conflict = await client.get(f"/discord/callback?code=c&state={link}", cookies=_cookies(user))
        assert conflict.status == 409
    finally:
        account = await prisma_client.discord_users.find_unique(where={"id": discord_id})
        if account is not None:
            await prisma_client.users.delete(where={"id": account.user_id})


async def test_discord_callback_requires_redirect(client, monkeypatch, prisma_client):
    discord_id = _name()
    _fake_discord(monkeypatch, discord_id, "discord-name")
    try:
        response = await client.get(f"/discord/callback?code=c&state={encode_state({'flow': 'login'})}")
        assert (response.status, await response.json()) == (400, {"error": "Missing redirect"})
    finally:
        account = await prisma_client.discord_users.find_unique(where={"id": discord_id})
        if account is not None:
            await prisma_client.users.delete(where={"id": account.user_id})


async def test_discord_callback_maps_oauth_errors(client, monkeypatch):
    async def fail(_code):
        raise DiscordOAuthError("bad code")

    monkeypatch.setattr(f"{DISCORD}._fetch_discord_token", fail)
    state = encode_state({"flow": "login", "redirect": "/x"})
    response = await client.get(f"/discord/callback?code=c&state={state}")
    assert (response.status, await response.json()) == (401, {"error": "bad code"})


# --- Lightning ----------------------------------------------------------------------------------

async def test_challenge_validates_flow_and_auth(client):
    assert (await client.get("/lightning/challenge?flow=x")).status == 400
    assert (await client.get("/lightning/challenge?flow=link")).status == 401


async def test_ws_rejects_missing_or_unknown_k1(client):
    assert await (await client.get("/lightning/ws")).json() == {"status": "ERROR", "reason": "missing k1"}
    unknown = await client.get("/lightning/ws?k1=unknown")
    assert (unknown.status, await unknown.json()) == (400, {"status": "ERROR", "reason": "invalid k1"})


async def test_verify_rejects_bad_requests(client):
    signing_key, key = _wallet()
    k1 = await _challenge(client)

    async def verify(**params):
        response = await client.get("/lightning/verify", params=params)
        return response.status, (await response.json()).get("reason")

    assert await verify(k1=k1) == (400, "missing k1, sig or key")
    assert await verify(k1="00", sig="00", key=key) == (400, "unknown k1")
    assert await verify(k1=k1, sig="zz", key=key) == (400, "invalid hex payload")
    other_wallet, _ = _wallet()
    assert await verify(k1=k1, sig=_sign(other_wallet, k1), key=key) == (401, "invalid signature")


async def test_verify_unknown_wallet_is_rejected_and_burns_the_challenge(client):
    signing_key, key = _wallet()
    k1 = await _challenge(client)
    params = {"k1": k1, "sig": _sign(signing_key, k1), "key": key}

    async with client.ws_connect(f"/lightning/ws?k1={k1}") as ws:
        response = await client.get("/lightning/verify", params=params)
        assert response.status == 403
        assert await ws.receive_json() == {"status": "ERROR", "reason": lightning.SIGNUP_DISABLED_REASON}

    assert (await client.get("/lightning/verify", params=params)).status == 409


async def test_verify_known_wallet_pushes_an_exchange_code(client, user, prisma_client):
    signing_key, key = _wallet()
    await prisma_client.ln_users.create(data={"ln_key": key, "user_id": user.id})
    k1 = await _challenge(client)

    async with client.ws_connect(f"/lightning/ws?k1={k1}") as ws:
        response = await client.get("/lightning/verify", params={"k1": k1, "sig": _sign(signing_key, k1), "key": key})
        assert await response.json() == {"status": "OK"}
        pushed = await ws.receive_json()

    exchanged = await client.post("/exchange", json={"code": pushed["code"]})
    assert exchanged.status == 200
    assert (await exchanged.json())["user"]["user_id"] == str(user.id)


async def test_verify_link_flow_attaches_the_wallet(client, user, prisma_client):
    # lnurl_auth.user_id porte un users.id mais sa clé étrangère vise ln_users.id (bug connu) :
    # on crée une ligne ln_users de même id pour pouvoir exercer le reste du flux.
    await prisma_client.ln_users.create(data={"id": user.id, "user_id": user.id})
    signing_key, key = _wallet()
    k1 = await _challenge(client, params={"flow": "link"}, cookies=_cookies(user))

    response = await client.get("/lightning/verify", params={"k1": k1, "sig": _sign(signing_key, k1), "key": key})
    assert response.status == 200
    assert await prisma_client.ln_users.find_first(where={"ln_key": key, "user_id": user.id})


# --- Session ------------------------------------------------------------------------------------

async def test_me(client, user):
    assert (await client.get("/me")).status == 401
    assert (await client.get("/me", cookies={"access_token": "x"})).status == 401
    response = await client.get("/me", cookies=_cookies(user))
    assert await response.json() == {"user_id": str(user.id), "pseudo": user.pseudo}


async def test_refresh_from_cookie_or_body(client, user, prisma_client):
    assert (await client.post("/refresh")).status == 401
    bad = await client.post("/refresh", json={"refresh_token": "x"})
    assert (bad.status, await bad.json()) == (401, {"error": "Invalid refresh token"})

    token = await create_refresh_token(prisma_client, user.id)
    first = await client.post("/refresh", cookies={"refresh_token": token})
    assert await first.json() == {"user_id": str(user.id), "pseudo": user.pseudo}
    _assert_session(first)

    client.session.cookie_jar.clear()
    second = await client.post("/refresh", json={"refresh_token": first.cookies["refresh_token"].value})
    assert second.status == 200

    client.session.cookie_jar.clear()
    await prisma_client.refresh_tokens.update_many(
        where={"user_id": user.id}, data={"expires_at": datetime(2000, 1, 1, tzinfo=timezone.utc)}
    )
    expired = await client.post("/refresh", json={"refresh_token": second.cookies["refresh_token"].value})
    assert (expired.status, await expired.json()) == (401, {"error": "Refresh token expired"})


async def test_logout(client):
    response = await client.delete("/logout")
    assert response.status == 200
    assert response.cookies["access_token"].value == ""


async def test_exchange(client, user):
    assert (await client.post("/exchange", data="{")).status == 400
    assert (await client.post("/exchange", json={})).status == 400
    assert (await client.post("/exchange", json={"code": "x"})).status == 401
    assert (await client.post("/exchange", json={"code": create_exchange_code(999999999)})).status == 404

    onboarding = await client.post("/exchange", json={"code": create_onboarding_code("ln-key")})
    body = await onboarding.json()
    assert body["status"] == "onboarding"
    assert decode_onboarding_token(body["session_token"])["ln_key"] == "ln-key"

    code = create_exchange_code(user.id)
    logged_in = await client.post("/exchange", json={"code": code})
    assert logged_in.status == 200
    _assert_session(logged_in)
    assert (await client.post("/exchange", json={"code": code})).status == 401


async def test_providers(client, user, prisma_client):
    assert (await client.get("/providers")).status == 401
    assert (await client.get("/providers", cookies={"access_token": "x"})).status == 401

    empty = await client.get("/providers", cookies=_cookies(user))
    assert await empty.json() == {"discord": False, "lightning": False, "credentials": False, "username": None}

    username = _name()
    await prisma_client.discord_users.create(data={"id": _name(), "discord_name": "d", "user_id": user.id})
    await prisma_client.ln_users.create(data={"ln_key": _name(), "user_id": user.id})
    await prisma_client.password_users.create(data={"username": username, "password": "h", "user_id": user.id})
    full = await client.get("/providers", cookies=_cookies(user))
    assert await full.json() == {"discord": True, "lightning": True, "credentials": True, "username": username}


# --- Utilisateurs -------------------------------------------------------------------------------

async def test_get_users(client, user):
    expected = {"id": user.id, "pseudo": user.pseudo}
    assert await (await client.get(f"/user/{user.id}")).json() == expected
    assert (await client.get("/user/abc")).status == 400
    assert (await client.get("/user/999999999")).status == 404
    assert await (await client.post("/users/by-ids", json={"ids": [user.id]})).json() == [expected]
    assert (await client.post("/users/by-ids", data="{")).status == 400
