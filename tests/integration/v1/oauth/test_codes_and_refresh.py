from datetime import datetime, timedelta, timezone

import jwt
import pytest

from src.v1.jwt import create_refresh_token, rotate_refresh_token as rotate_web_refresh_token
from src.v1.services.oauth.codes import consume_authorization_code, create_authorization_code
from src.v1.services.oauth.refresh import issue_refresh_token, revoke_refresh_token, rotate_refresh_token

CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
MOBILE = "chauffagistes-mobile"
RELAY = "chauffagistes-relay"


async def _user(db, pseudo="alice"):
    return await db.users.create(data={"pseudo": pseudo})


async def _code(db, user, **overrides):
    args = dict(client_id=MOBILE, user_id=user.id, redirect_uri="fr.chauffagistes.app://oauth/callback", code_challenge=CHALLENGE, scope="app")
    return await create_authorization_code(db, **{**args, **overrides})


@pytest.mark.asyncio
async def test_code_is_single_use(prisma_tx):
    user = await _user(prisma_tx)
    code = await _code(prisma_tx, user)

    first = await consume_authorization_code(prisma_tx, code)
    second = await consume_authorization_code(prisma_tx, code)

    assert first is not None and first.user_id == user.id and first.code_challenge == CHALLENGE
    assert second is None


@pytest.mark.asyncio
async def test_code_is_stored_hashed(prisma_tx):
    user = await _user(prisma_tx)
    code = await _code(prisma_tx, user)

    rows = await prisma_tx.oauth_codes.find_many()

    assert all(code not in r.code_hash for r in rows)


@pytest.mark.asyncio
async def test_unknown_code_is_rejected(prisma_tx):
    assert await consume_authorization_code(prisma_tx, "nope") is None


@pytest.mark.asyncio
async def test_expired_code_is_rejected_and_purged_on_next_creation(prisma_tx):
    user = await _user(prisma_tx)
    code = await _code(prisma_tx, user)
    await prisma_tx.oauth_codes.update_many(where={}, data={"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)})

    assert await consume_authorization_code(prisma_tx, code) is None

    await _code(prisma_tx, user)
    assert await prisma_tx.oauth_codes.count() == 1


@pytest.mark.asyncio
async def test_rotation_issues_a_new_token_in_the_same_family(prisma_tx):
    user = await _user(prisma_tx)
    first = await issue_refresh_token(prisma_tx, user.id, MOBILE, "iPhone")

    got_user, second = await rotate_refresh_token(prisma_tx, first, MOBILE)

    assert got_user.id == user.id and second != first
    rows = await prisma_tx.refresh_tokens.find_many(where={"user_id": user.id})
    assert len(rows) == 2 and len({r.family_id for r in rows}) == 1
    assert {r.device_name for r in rows} == {"iPhone"}
    assert sum(r.rotated_at is not None for r in rows) == 1


@pytest.mark.asyncio
async def test_reusing_a_rotated_token_revokes_the_whole_family(prisma_tx):
    user = await _user(prisma_tx)
    first = await issue_refresh_token(prisma_tx, user.id, MOBILE)
    _, second = await rotate_refresh_token(prisma_tx, first, MOBILE)

    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, first, MOBILE)

    # Le token légitime le plus récent est lui aussi révoqué : on ne sait pas qui détient quoi.
    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, second, MOBILE)


@pytest.mark.asyncio
async def test_replay_does_not_touch_other_devices(prisma_tx):
    user = await _user(prisma_tx)
    phone = await issue_refresh_token(prisma_tx, user.id, MOBILE)
    tablet = await issue_refresh_token(prisma_tx, user.id, MOBILE)
    await rotate_refresh_token(prisma_tx, phone, MOBILE)
    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, phone, MOBILE)

    await rotate_refresh_token(prisma_tx, tablet, MOBILE)


@pytest.mark.asyncio
async def test_token_cannot_be_used_by_another_client_and_is_not_revoked_by_it(prisma_tx):
    user = await _user(prisma_tx)
    token = await issue_refresh_token(prisma_tx, user.id, RELAY)

    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, token, MOBILE)

    await rotate_refresh_token(prisma_tx, token, RELAY)


@pytest.mark.asyncio
async def test_expired_refresh_token(prisma_tx):
    user = await _user(prisma_tx)
    token = await issue_refresh_token(prisma_tx, user.id, MOBILE)
    await prisma_tx.refresh_tokens.update_many(where={}, data={"expires_at": datetime.now(timezone.utc) - timedelta(days=1)})

    with pytest.raises(jwt.ExpiredSignatureError):
        await rotate_refresh_token(prisma_tx, token, MOBILE)


@pytest.mark.asyncio
async def test_revoke_kills_the_family_and_is_silent_for_unknown_tokens(prisma_tx):
    user = await _user(prisma_tx)
    token = await issue_refresh_token(prisma_tx, user.id, MOBILE)

    await revoke_refresh_token(prisma_tx, "unknown", MOBILE)
    await revoke_refresh_token(prisma_tx, token, RELAY)  # mauvais client : sans effet
    await rotate_refresh_token(prisma_tx, token, MOBILE)  # toujours valide
    await revoke_refresh_token(prisma_tx, token, MOBILE)  # déjà tourné, mais la famille est révoquée

    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, token, MOBILE)


@pytest.mark.asyncio
async def test_oauth_refresh_token_cannot_become_a_web_session(prisma_tx):
    """Sinon un token de relais (scope limité) s'échangerait sur /refresh contre un cookie web complet."""
    user = await _user(prisma_tx)
    token = await issue_refresh_token(prisma_tx, user.id, RELAY)

    with pytest.raises(jwt.InvalidTokenError):
        await rotate_web_refresh_token(prisma_tx, token)


@pytest.mark.asyncio
async def test_legacy_web_refresh_still_works_and_is_not_usable_through_oauth(prisma_tx):
    user = await _user(prisma_tx)
    web_token = await create_refresh_token(prisma_tx, user.id)

    with pytest.raises(jwt.InvalidTokenError):
        await rotate_refresh_token(prisma_tx, web_token, MOBILE)

    got_user, new_token = await rotate_web_refresh_token(prisma_tx, web_token)
    assert got_user.id == user.id and new_token != web_token
