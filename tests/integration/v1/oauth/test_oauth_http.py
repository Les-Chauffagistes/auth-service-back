from urllib.parse import parse_qs, quote, urlsplit

import jwt
import pytest

from src.settings import settings
from src.v1.jwt import create_access_token, create_refresh_token
from src.v1.services.oauth.pkce import compute_s256_challenge

VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = compute_s256_challenge(VERIFIER)
MOBILE = "chauffagistes-mobile"
RELAY = "chauffagistes-relay"
MOBILE_REDIRECT = "fr.chauffagistes.app://oauth/callback"
RELAY_REDIRECT = "http://127.0.0.1:53682/callback"


def _authorize_query(**overrides) -> str:
    params = {
        "response_type": "code",
        "client_id": MOBILE,
        "redirect_uri": MOBILE_REDIRECT,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "xyz",
        **overrides,
    }
    return "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items() if v is not None)


def _session_cookie(user) -> dict:
    return {"access_token": create_access_token(user.id, user.pseudo)}


def _redirect_params(response) -> dict:
    assert response.status == 302
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["Location"]).query).items()}


async def _authorize(client, user, **overrides) -> dict:
    response = await client.get(f"/oauth/authorize?{_authorize_query(**overrides)}", cookies=_session_cookie(user), allow_redirects=False)
    return _redirect_params(response)


async def _authorize_relay(client, user, **overrides) -> dict:
    """Le relais passe par l'écran de consentement du front : authorize -> /consent -> POST approve."""
    overrides = {"client_id": RELAY, "redirect_uri": RELAY_REDIRECT, "scope": "relay:settings", **overrides}
    response = await client.get(f"/oauth/authorize?{_authorize_query(**overrides)}", cookies=_session_cookie(user), allow_redirects=False)
    assert response.status == 302
    request_token = parse_qs(urlsplit(response.headers["Location"]).query)["request"][0]
    decision = await client.post("/oauth/consent", json={"request": request_token, "approve": True}, cookies=_session_cookie(user))
    assert decision.status == 200
    return {k: v[0] for k, v in parse_qs(urlsplit((await decision.json())["redirect_to"]).query).items()}


async def _token(client, **form):
    return await client.post("/oauth/token", data=form)


def _exchange_form(code, client_id=MOBILE, redirect_uri=MOBILE_REDIRECT, verifier=VERIFIER):
    return dict(grant_type="authorization_code", code=code, client_id=client_id, redirect_uri=redirect_uri, code_verifier=verifier)


@pytest.mark.asyncio
async def test_mobile_full_flow(client, user):
    params = await _authorize(client, user)
    assert params["state"] == "xyz"

    response = await _token(client, **_exchange_form(params["code"]))
    body = await response.json()

    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert body["token_type"] == "Bearer" and body["expires_in"] == 900 and body["scope"] == "app"
    assert body["user"] == {"user_id": str(user.id), "pseudo": user.pseudo}
    assert "Set-Cookie" not in response.headers

    me = await client.get("/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status == 200
    assert (await me.json())["pseudo"] == user.pseudo
    assert jwt.decode(body["access_token"], settings.jwt_secret, algorithms=["HS256"])["client_id"] == MOBILE


@pytest.mark.asyncio
async def test_refresh_grant_rotates_and_replay_is_rejected(client, user):
    first = await (await _token(client, **_exchange_form((await _authorize(client, user))["code"]))).json()

    rotated = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=first["refresh_token"])
    second = await rotated.json()
    assert rotated.status == 200 and second["refresh_token"] != first["refresh_token"]

    replay = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=first["refresh_token"])
    assert replay.status == 400 and (await replay.json())["error"] == "invalid_grant"

    after_replay = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=second["refresh_token"])
    assert after_replay.status == 400


@pytest.mark.asyncio
async def test_code_cannot_be_exchanged_twice(client, user):
    code = (await _authorize(client, user))["code"]

    assert (await _token(client, **_exchange_form(code))).status == 200
    second = await _token(client, **_exchange_form(code))

    assert second.status == 400 and (await second.json())["error"] == "invalid_grant"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"verifier": "B" * 43},
        {"redirect_uri": "fr.chauffagistes.app://oauth/other"},
        {"client_id": RELAY},
    ],
)
async def test_exchange_with_wrong_verifier_redirect_or_client_fails(client, user, overrides):
    code = (await _authorize(client, user))["code"]

    response = await _token(client, **_exchange_form(code, **overrides))

    assert response.status == 400
    assert (await response.json())["error"] == "invalid_grant"
    # Le code est brûlé même sur échec : pas de deuxième tentative en devinant le verifier.
    assert (await _token(client, **_exchange_form(code))).status == 400


@pytest.mark.asyncio
async def test_token_endpoint_accepts_json(client, user):
    code = (await _authorize(client, user))["code"]

    response = await client.post("/oauth/token", json=_exchange_form(code))

    assert response.status == 200


@pytest.mark.asyncio
async def test_unauthenticated_authorize_goes_through_login_and_resumes(client, user, monkeypatch):
    monkeypatch.setattr(settings, "login_url", "https://front.example/login")
    monkeypatch.setattr(settings, "public_base_url", "https://api.example")

    response = await client.get(f"/oauth/authorize?{_authorize_query()}", allow_redirects=False)

    assert response.status == 302
    location = urlsplit(response.headers["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == "https://front.example/login"
    redirect = parse_qs(location.query)["redirect"][0]
    assert redirect.startswith("https://api.example/oauth/authorize/resume?request=")
    # Le front réinjecte `redirect` tel quel dans une autre URL : aucun & ne doit y figurer.
    assert "&" not in redirect

    resume_path = redirect.removeprefix("https://api.example")
    resumed = await client.get(resume_path, cookies=_session_cookie(user), allow_redirects=False)
    params = _redirect_params(resumed)
    assert params["state"] == "xyz"
    assert (await _token(client, **_exchange_form(params["code"]))).status == 200


@pytest.mark.asyncio
async def test_resume_with_garbage_is_an_error_page(client):
    for path in ("/oauth/authorize/resume", "/oauth/authorize/resume?request=garbage"):
        response = await client.get(path, allow_redirects=False)
        assert response.status == 400


@pytest.mark.asyncio
async def test_expired_access_cookie_is_silently_renewed_from_the_refresh_cookie(client, user, prisma_client):
    refresh = await create_refresh_token(prisma_client, user.id)

    response = await client.get(
        f"/oauth/authorize?{_authorize_query()}", cookies={"refresh_token": refresh}, allow_redirects=False
    )

    assert "code" in _redirect_params(response)
    set_cookies = response.headers.getall("Set-Cookie")
    assert any(c.startswith("access_token=") for c in set_cookies)
    new_refresh = next(c for c in set_cookies if c.startswith("refresh_token=")).split(";")[0].split("=", 1)[1]
    assert new_refresh and new_refresh != refresh


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"redirect_uri": "https://evil.example/cb"}, "invalid_request"),
        ({"redirect_uri": None}, "invalid_request"),
        ({"client_id": "unknown"}, "invalid_client"),
        ({"client_id": RELAY}, "invalid_request"),  # redirect mobile non valable pour le relais
    ],
)
async def test_bad_client_or_redirect_never_redirects(client, user, overrides, expected):
    response = await client.get(
        f"/oauth/authorize?{_authorize_query(**overrides)}", cookies=_session_cookie(user), allow_redirects=False
    )

    assert response.status == 400
    assert "Location" not in response.headers
    assert (await response.json())["error"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge_method": None}, "invalid_request"),
        ({"code_challenge": "short"}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"scope": "relay:settings"}, "invalid_scope"),
        ({"scope": "app admin"}, "invalid_scope"),
    ],
)
async def test_protocol_errors_are_returned_to_the_client_redirect_with_state(client, user, overrides, expected):
    params = await _authorize(client, user, **overrides)

    assert params["error"] == expected
    assert params["state"] == "xyz"
    assert "code" not in params


@pytest.mark.asyncio
async def test_relay_flow_gets_a_cloistered_token(client, user):
    params = await _authorize_relay(client, user)
    assert "code" in params and params["state"] == "xyz"

    response = await _token(client, **_exchange_form(params["code"], client_id=RELAY, redirect_uri=RELAY_REDIRECT), device_name="Raspberry maison")
    body = await response.json()
    assert response.status == 200 and body["scope"] == "relay:settings"

    claims = jwt.decode(body["access_token"], settings.jwt_secret, algorithms=["HS256"])
    assert claims["type"] == "relay" and claims["scope"] == "relay:settings"
    # Inutilisable comme token d'accès « complet » : /me (comme les autres services) le refuse.
    assert (await client.get("/me", headers={"Authorization": f"Bearer {body['access_token']}"})).status == 401

    # ... et son refresh token ne s'échange pas contre une session web.
    web_refresh = await client.post("/refresh", json={"refresh_token": body["refresh_token"]})
    assert web_refresh.status == 401

    again = await _token(client, grant_type="refresh_token", client_id=RELAY, refresh_token=body["refresh_token"])
    assert again.status == 200 and (await again.json())["scope"] == "relay:settings"


@pytest.mark.asyncio
async def test_relay_token_not_usable_with_mobile_client(client, user):
    params = await _authorize_relay(client, user)
    body = await (await _token(client, **_exchange_form(params["code"], client_id=RELAY, redirect_uri=RELAY_REDIRECT))).json()

    response = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=body["refresh_token"])

    assert response.status == 400


@pytest.mark.asyncio
async def test_revoke_invalidates_the_refresh_token(client, user):
    body = await (await _token(client, **_exchange_form((await _authorize(client, user))["code"]))).json()

    revoked = await client.post("/oauth/revoke", data={"token": body["refresh_token"], "client_id": MOBILE})
    unknown = await client.post("/oauth/revoke", data={"token": "unknown", "client_id": MOBILE})
    refresh = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=body["refresh_token"])

    assert revoked.status == 200 and unknown.status == 200
    assert refresh.status == 400


@pytest.mark.asyncio
async def test_token_endpoint_errors(client):
    assert (await _token(client, grant_type="authorization_code", client_id="nope")).status == 401
    unsupported = await _token(client, grant_type="password", client_id=MOBILE)
    assert (await unsupported.json())["error"] == "unsupported_grant_type"
    missing = await _token(client, grant_type="authorization_code", client_id=MOBILE)
    assert (await missing.json())["error"] == "invalid_request"
    assert (await client.post("/oauth/revoke", data={"token": "x", "client_id": "nope"})).status == 401


@pytest.mark.asyncio
async def test_legacy_endpoints_still_work_with_cookies(client, user):
    me = await client.get("/me", cookies=_session_cookie(user))

    assert me.status == 200
    assert (await client.get("/me")).status == 401
    assert (await client.get("/providers")).status == 401
    assert (await client.get("/providers", headers={"Authorization": f"Bearer {_session_cookie(user)['access_token']}"})).status == 200


@pytest.mark.asyncio
async def test_aasa_is_404_until_configured_then_served_as_json(client, monkeypatch):
    monkeypatch.setattr(settings, "apple_app_ids", "")
    assert (await client.get("/.well-known/apple-app-site-association")).status == 404

    monkeypatch.setattr(settings, "apple_app_ids", "ABCDE12345.fr.chauffagistes.app, ABCDE12345.fr.chauffagistes.app.dev")
    response = await client.get("/.well-known/apple-app-site-association", allow_redirects=False)

    assert response.status == 200 and response.content_type == "application/json"
    detail = (await response.json())["applinks"]["details"][0]
    assert detail["appIDs"] == ["ABCDE12345.fr.chauffagistes.app", "ABCDE12345.fr.chauffagistes.app.dev"]
    assert detail["components"] == [{"/": "/oauth/app-callback"}]


@pytest.mark.asyncio
async def test_discovery_metadata_and_callback_fallback(client, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://api.example")

    meta = await (await client.get("/.well-known/oauth-authorization-server")).json()

    assert meta["token_endpoint"] == "https://api.example/oauth/token"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert (await client.get("/oauth/app-callback")).status == 200


@pytest.mark.asyncio
async def test_concurrent_refreshes_of_the_same_token_let_only_one_through(client, user):
    import asyncio

    body = await (await _token(client, **_exchange_form((await _authorize(client, user))["code"]))).json()
    form = dict(grant_type="refresh_token", client_id=MOBILE, refresh_token=body["refresh_token"])

    results = await asyncio.gather(*(_token(client, **form) for _ in range(5)))

    assert sorted(r.status for r in results).count(200) <= 1
    # Quel que soit le gagnant, la famille est révoquée dès qu'un perdant est détecté.
    if any(r.status == 400 for r in results):
        winner = next((r for r in results if r.status == 200), None)
        if winner is not None:
            again = await _token(client, grant_type="refresh_token", client_id=MOBILE, refresh_token=(await winner.json())["refresh_token"])
            assert again.status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("competitor", ["replay", "logout"])
async def test_revocation_during_a_rotation_leaves_no_active_token(prisma_client, user, monkeypatch, competitor):
    """Ralentit l'insertion pour forcer la révocation à tomber au milieu de la rotation."""
    import asyncio

    from src.v1.services.oauth import refresh

    token = await refresh.issue_refresh_token(prisma_client, user.id, MOBILE)
    original_insert = refresh._insert
    inserting = asyncio.Event()

    async def slow_insert(db, **kwargs):
        inserting.set()
        await asyncio.sleep(0.3)
        return await original_insert(db, **kwargs)

    monkeypatch.setattr(refresh, "_insert", slow_insert)

    async def compete():
        await inserting.wait()
        if competitor == "replay":
            with pytest.raises(jwt.InvalidTokenError):
                await refresh.rotate_refresh_token(prisma_client, token, MOBILE)
        else:
            await refresh.revoke_refresh_token(prisma_client, token, MOBILE)

    await asyncio.gather(refresh.rotate_refresh_token(prisma_client, token, MOBILE), compete())

    assert await prisma_client.refresh_tokens.count(where={"user_id": user.id, "revoked_at": None}) == 0
