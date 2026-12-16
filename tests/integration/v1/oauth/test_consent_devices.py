from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from src.settings import settings
from src.v1.jwt import create_access_token, create_consent_token, create_refresh_token
from src.v1.services.oauth import refresh as refresh_service
from src.v1.services.oauth.pkce import compute_s256_challenge

VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = compute_s256_challenge(VERIFIER)
RELAY = "chauffagistes-relay"
MOBILE = "chauffagistes-mobile"
RELAY_REDIRECT = "http://127.0.0.1:53682/callback"
FRONT = "https://front.example"


@pytest.fixture(autouse=True)
def _urls(monkeypatch):
    monkeypatch.setattr(settings, "login_url", f"{FRONT}/login")
    monkeypatch.setattr(settings, "public_base_url", "https://api.example")


def _cookie(user):
    return {"access_token": create_access_token(user.id, user.pseudo)}


def _authorize_url(**overrides):
    params = {
        "response_type": "code", "client_id": RELAY, "redirect_uri": RELAY_REDIRECT, "code_challenge": CHALLENGE,
        "code_challenge_method": "S256", "state": "st", "scope": "relay:settings", **overrides,
    }
    return "/oauth/authorize?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in params.items())


async def _consent_token(client, user) -> str:
    response = await client.get(_authorize_url(), cookies=_cookie(user), allow_redirects=False)
    location = urlsplit(response.headers["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{FRONT}/consent"
    return parse_qs(location.query)["request"][0]


async def _other_user(prisma_client, pseudo):
    return await prisma_client.users.create(data={"pseudo": pseudo})


@pytest.mark.asyncio
async def test_relay_never_gets_a_code_without_consent(client, user):
    response = await client.get(_authorize_url(), cookies=_cookie(user), allow_redirects=False)

    assert "code=" not in response.headers["Location"]
    assert response.headers["Location"].startswith(f"{FRONT}/consent?request=")


@pytest.mark.asyncio
async def test_mobile_is_first_party_and_skips_consent(client, user):
    response = await client.get(
        _authorize_url(client_id=MOBILE, redirect_uri="fr.chauffagistes.app://oauth/callback", scope="app"),
        cookies=_cookie(user), allow_redirects=False,
    )

    assert "code=" in response.headers["Location"]


@pytest.mark.asyncio
async def test_consent_details(client, user):
    token = await _consent_token(client, user)

    response = await client.get(f"/oauth/consent?request={token}", cookies=_cookie(user))
    body = await response.json()

    assert response.status == 200
    assert body["client_name"] == "Relais Chauffagistes"
    assert body["scope_labels"] == ["Lire et modifier les réglages de vos mineurs"]
    assert body["redirect_host"] == "127.0.0.1:53682"
    assert body["user"] == {"user_id": str(user.id), "pseudo": user.pseudo}


@pytest.mark.asyncio
async def test_deny_redirects_with_access_denied_and_state_and_issues_no_code(client, user, prisma_client):
    token = await _consent_token(client, user)
    before = await prisma_client.oauth_codes.count()

    response = await client.post("/oauth/consent", json={"request": token, "approve": False}, cookies=_cookie(user))
    query = parse_qs(urlsplit((await response.json())["redirect_to"]).query)

    assert query == {"error": ["access_denied"], "state": ["st"]}
    assert await prisma_client.oauth_codes.count() == before


@pytest.mark.asyncio
async def test_consent_requires_a_session(client, user):
    token = await _consent_token(client, user)

    assert (await client.get(f"/oauth/consent?request={token}")).status == 401
    assert (await client.post("/oauth/consent", json={"request": token, "approve": True})).status == 401


@pytest.mark.asyncio
async def test_consent_is_bound_to_the_user_who_started_it(client, user, prisma_client):
    token = await _consent_token(client, user)
    other = await _other_user(prisma_client, "consent-intruder")
    try:
        assert (await client.get(f"/oauth/consent?request={token}", cookies=_cookie(other))).status == 403
        resp = await client.post("/oauth/consent", json={"request": token, "approve": True}, cookies=_cookie(other))
        assert resp.status == 403
    finally:
        await prisma_client.users.delete(where={"id": other.id})


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["", "garbage"])
async def test_consent_rejects_invalid_tokens(client, user, token):
    assert (await client.get(f"/oauth/consent?request={token}", cookies=_cookie(user))).status == 400


@pytest.mark.asyncio
async def test_other_token_types_are_not_accepted_as_consent(client, user):
    resp = await client.get(f"/oauth/consent?request={_cookie(user)['access_token']}", cookies=_cookie(user))

    assert resp.status == 400


@pytest.mark.asyncio
async def test_consent_token_for_a_redirect_the_client_no_longer_allows_is_rejected(client, user):
    token = create_consent_token(
        {"client_id": RELAY, "redirect_uri": "http://evil.example/callback", "code_challenge": CHALLENGE, "scope": "relay:settings"}, user.id
    )

    resp = await client.post("/oauth/consent", json={"request": token, "approve": True}, cookies=_cookie(user))

    assert resp.status == 400


@pytest.mark.asyncio
async def test_consent_post_is_not_csrfable(client, user):
    token = await _consent_token(client, user)

    form = await client.post("/oauth/consent", data={"request": token, "approve": "true"}, cookies=_cookie(user))
    foreign = await client.post(
        "/oauth/consent", json={"request": token, "approve": True}, cookies=_cookie(user), headers={"Origin": "https://evil.example"}
    )
    not_bool = await client.post("/oauth/consent", json={"request": token, "approve": "true"}, cookies=_cookie(user))

    assert form.status == 400 and foreign.status == 400 and not_bool.status == 400


@pytest.mark.asyncio
async def test_consent_accepts_the_front_origin(client, user):
    token = await _consent_token(client, user)

    resp = await client.post(
        "/oauth/consent", json={"request": token, "approve": True}, cookies=_cookie(user),
        headers={"Origin": "https://auth.chauffagistes-btc.fr"},
    )

    assert resp.status == 200


@pytest.mark.asyncio
async def test_silently_renewed_web_session_survives_the_redirect_to_consent(client, user, prisma_client):
    refresh = await create_refresh_token(prisma_client, user.id)

    response = await client.get(_authorize_url(), cookies={"refresh_token": refresh}, allow_redirects=False)

    assert response.headers["Location"].startswith(f"{FRONT}/consent?request=")
    assert any(c.startswith("refresh_token=") for c in response.headers.getall("Set-Cookie"))


# --- appareils ------------------------------------------------------------------------------

async def _login(client, user, device_name=None, relay=False):
    if relay:
        token = await _consent_token(client, user)
        decision = await client.post("/oauth/consent", json={"request": token, "approve": True}, cookies=_cookie(user))
        redirect_uri, client_id = RELAY_REDIRECT, RELAY
        code = parse_qs(urlsplit((await decision.json())["redirect_to"]).query)["code"][0]
    else:
        redirect_uri, client_id = "fr.chauffagistes.app://oauth/callback", MOBILE
        r = await client.get(_authorize_url(client_id=client_id, redirect_uri=redirect_uri, scope="app"), cookies=_cookie(user), allow_redirects=False)
        code = parse_qs(urlsplit(r.headers["Location"]).query)["code"][0]
    form = dict(grant_type="authorization_code", code=code, client_id=client_id, redirect_uri=redirect_uri, code_verifier=VERIFIER)
    if device_name:
        form["device_name"] = device_name
    return await (await client.post("/oauth/token", data=form)).json()


@pytest.mark.asyncio
async def test_devices_lists_one_entry_per_login_even_after_rotations(client, user):
    phone = await _login(client, user, "iPhone de Hugo")
    await client.post("/oauth/token", data=dict(grant_type="refresh_token", client_id=MOBILE, refresh_token=phone["refresh_token"]))
    await _login(client, user, "Raspberry", relay=True)

    response = await client.get("/oauth/devices", cookies=_cookie(user))
    devices = (await response.json())["devices"]

    assert response.status == 200 and len(devices) == 2
    assert {(d["device_name"], d["client_name"]) for d in devices} == {
        ("iPhone de Hugo", "Application Chauffagistes"), ("Raspberry", "Relais Chauffagistes"),
    }
    assert devices[0]["last_used_at"] >= devices[1]["last_used_at"]
    assert all(d["created_at"] <= d["last_used_at"] for d in devices)


@pytest.mark.asyncio
async def test_devices_accepts_a_bearer_token_and_requires_auth(client, user):
    tokens = await _login(client, user, "iPhone")

    ok = await client.get("/oauth/devices", headers={"Authorization": f"Bearer {tokens['access_token']}"})

    assert ok.status == 200 and len((await ok.json())["devices"]) == 1
    assert (await client.get("/oauth/devices")).status == 401


@pytest.mark.asyncio
async def test_web_sessions_are_not_listed_as_devices(client, user, prisma_client):
    await create_refresh_token(prisma_client, user.id)

    assert (await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"] == []


@pytest.mark.asyncio
async def test_revoking_a_device_ends_its_session_only(client, user):
    phone = await _login(client, user, "iPhone")
    tablet = await _login(client, user, "iPad")
    family = next(d for d in (await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"] if d["device_name"] == "iPhone")["family_id"]

    revoked = await client.delete(f"/oauth/devices/{family}", cookies=_cookie(user))

    assert revoked.status == 200
    refresh = lambda t: client.post("/oauth/token", data=dict(grant_type="refresh_token", client_id=MOBILE, refresh_token=t["refresh_token"]))
    assert (await refresh(phone)).status == 400
    assert (await refresh(tablet)).status == 200
    assert [d["device_name"] for d in (await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"]] == ["iPad"]


@pytest.mark.asyncio
async def test_cannot_revoke_someone_elses_device_or_an_unknown_one(client, user, prisma_client):
    await _login(client, user, "iPhone")
    family = (await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"][0]["family_id"]
    other = await _other_user(prisma_client, "device-intruder")
    try:
        assert (await client.delete(f"/oauth/devices/{family}", cookies=_cookie(other))).status == 404
    finally:
        await prisma_client.users.delete(where={"id": other.id})

    assert (await client.delete("/oauth/devices/unknown", cookies=_cookie(user))).status == 404
    assert (await client.delete(f"/oauth/devices/{family}")).status == 401
    assert len((await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"]) == 1
    foreign = await client.delete(f"/oauth/devices/{family}", cookies=_cookie(user), headers={"Origin": "https://evil.example"})
    assert foreign.status == 403


@pytest.mark.asyncio
async def test_expired_sessions_are_not_listed(client, user, prisma_client):
    await _login(client, user, "iPhone")
    await prisma_client.refresh_tokens.update_many(
        where={"user_id": user.id}, data={"expires_at": datetime.now(timezone.utc) - timedelta(days=1)}
    )

    assert (await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"] == []


# --- période de grâce -------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_grace_period_tolerates_a_lost_response_then_stops(client, user, prisma_client, monkeypatch):
    monkeypatch.setattr(settings, "oauth_refresh_grace_seconds", 10)
    first = await _login(client, user, "iPhone")
    form = dict(grant_type="refresh_token", client_id=MOBILE, refresh_token=first["refresh_token"])

    assert (await client.post("/oauth/token", data=form)).status == 200   # réponse « perdue »
    retry = await client.post("/oauth/token", data=form)                   # retry avec l'ancien token
    assert retry.status == 200
    retried = await retry.json()
    assert retried["refresh_token"] != first["refresh_token"]
    assert len((await (await client.get("/oauth/devices", cookies=_cookie(user))).json())["devices"]) == 1

    await prisma_client.refresh_tokens.update_many(
        where={"user_id": user.id, "rotated_at": {"not": None}}, data={"rotated_at": datetime.now(timezone.utc) - timedelta(seconds=11)}
    )
    late = await client.post("/oauth/token", data=form)
    assert late.status == 400
    # Rejeu hors grâce : toute la famille est révoquée, y compris le token frère.
    assert (await client.post("/oauth/token", data=dict(form, refresh_token=retried["refresh_token"]))).status == 400


@pytest.mark.asyncio
async def test_grace_is_off_by_default(client, user):
    assert settings.oauth_refresh_grace_seconds == 0
    first = await _login(client, user)
    form = dict(grant_type="refresh_token", client_id=MOBILE, refresh_token=first["refresh_token"])
    await client.post("/oauth/token", data=form)

    assert (await client.post("/oauth/token", data=form)).status == 400


# --- assetlinks ------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_assetlinks_404_until_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "android_package_name", "")
    monkeypatch.setattr(settings, "android_cert_fingerprints", "")
    assert (await client.get("/.well-known/assetlinks.json")).status == 404

    monkeypatch.setattr(settings, "android_package_name", "fr.chauffagistes.app")
    assert (await client.get("/.well-known/assetlinks.json")).status == 404  # empreinte manquante

    monkeypatch.setattr(settings, "android_cert_fingerprints", "AA:BB, CC:DD")
    body = await (await client.get("/.well-known/assetlinks.json")).json()

    assert body[0]["relation"] == ["delegate_permission/common.handle_all_urls"]
    assert body[0]["target"] == {"namespace": "android_app", "package_name": "fr.chauffagistes.app", "sha256_cert_fingerprints": ["AA:BB", "CC:DD"]}
