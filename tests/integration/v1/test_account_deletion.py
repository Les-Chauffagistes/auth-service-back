import asyncio
from uuid import uuid4

import pytest

from src.settings import Settings, settings
from src.v1.jwt import create_access_token, create_refresh_token
from src.v1.services.account_deletion import service
from src.v1.services.account_deletion.guard import AccountDeletionPendingError
from src.v1.services.db_utils import create_with_sequence_repair
from src.v1.services.oauth.refresh import issue_refresh_token, rotate_refresh_token

TOKENS = {"coins": "c" * 32, "shop": "s" * 32}


@pytest.fixture(autouse=True)
def consumers(monkeypatch):
    monkeypatch.setattr(settings, "deletion_service_tokens", dict(TOKENS))


@pytest.fixture
def published(monkeypatch):
    """Publie immédiatement les suppressions."""
    monkeypatch.setattr(service, "PUBLICATION_DELAY", -service.PUBLICATION_DELAY)


def _cookies(user) -> dict:
    return {"access_token": create_access_token(user.id, user.pseudo)}


def _auth(name) -> dict:
    return {"Authorization": f"Bearer {TOKENS[name]}"}


async def _pending(client, name) -> set[str]:
    response = await client.get("/internal/deletions/pending", headers=_auth(name))
    assert response.status == 200
    return {d["user_id"] for d in (await response.json())["deletions"]}


async def _ack(client, name, user, status="done", **extra):
    return await client.post(
        f"/internal/deletions/{user.id}/ack", headers=_auth(name), json={"status": status, **extra}
    )


async def _delete(client, user):
    return await client.delete("/account", cookies=_cookies(user))


async def test_request_revokes_sessions_and_clears_cookies(client, user, prisma_client):
    web = await create_refresh_token(prisma_client, user.id)
    mobile = await issue_refresh_token(prisma_client, user.id, "chauffagistes-mobile")

    response = await _delete(client, user)

    assert response.status == 202
    assert response.cookies["access_token"].value == ""
    assert await prisma_client.refresh_tokens.count(where={"user_id": user.id, "revoked_at": None}) == 0
    client.session.cookie_jar.clear()
    assert (await client.post("/refresh", json={"refresh_token": web})).status == 401
    with pytest.raises(Exception):
        await rotate_refresh_token(prisma_client, mobile, "chauffagistes-mobile")
    assert (await _delete(client, user)).status == 202  # idempotent


async def test_no_new_token_while_deletion_is_pending(client, user, prisma_client):
    payload = {"username": f"del-{uuid4().hex[:12]}", "password": "secret"}
    assert (await client.post("/credentials/link", json=payload, cookies=_cookies(user))).status == 200
    assert (await _delete(client, user)).status == 202
    client.session.cookie_jar.clear()

    response = await client.post("/login-or-register", json=payload)

    assert response.status == 403 and not response.cookies
    with pytest.raises(AccountDeletionPendingError):
        await create_refresh_token(prisma_client, user.id)
    with pytest.raises(AccountDeletionPendingError):
        await issue_refresh_token(prisma_client, user.id, "chauffagistes-mobile")


async def test_request_is_refused_when_it_cannot_succeed(client, user, monkeypatch):
    assert (await client.delete("/account")).status == 401
    foreign = await client.delete("/account", cookies=_cookies(user), headers={"Origin": "https://evil.example"})
    assert foreign.status == 403
    monkeypatch.setattr(settings, "deletion_service_tokens", {})
    assert (await _delete(client, user)).status == 503


async def test_internal_routes_require_a_service_token(client):
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "c" * 32}):
        assert (await client.get("/internal/deletions/pending", headers=headers)).status == 401
        assert (await client.post("/internal/deletions/1/ack", headers=headers, json={})).status == 401


async def test_deletion_is_not_published_while_access_tokens_live(client, user):
    await _delete(client, user)

    assert str(user.id) not in await _pending(client, "coins")
    assert (await _ack(client, "coins", user)).status == 404


async def test_user_is_deleted_once_every_service_is_done(client, prisma_client, published):
    user = await prisma_client.users.create(data={"pseudo": "to-delete"})
    await create_refresh_token(prisma_client, user.id)
    await _delete(client, user)

    assert str(user.id) in await _pending(client, "coins")
    assert (await _ack(client, "coins", user)).status == 200
    assert str(user.id) not in await _pending(client, "coins")

    assert (await _ack(client, "shop", user, "blocked", reason="commande en cours")).status == 200
    assert str(user.id) in await _pending(client, "shop")
    assert await prisma_client.users.find_unique(where={"id": user.id}) is not None

    assert (await _ack(client, "shop", user)).status == 200
    assert await prisma_client.users.find_unique(where={"id": user.id}) is None
    assert await prisma_client.refresh_tokens.count(where={"user_id": user.id}) == 0
    deletion = await prisma_client.account_deletions.find_unique(where={"user_id": user.id})
    assert deletion.completed_at is not None
    assert (await _ack(client, "shop", user)).status == 200  # rejouable


async def test_simultaneous_acks_finalize(client, prisma_client, published):
    for _ in range(5):
        user = await prisma_client.users.create(data={"pseudo": "concurrent"})
        await _delete(client, user)
        responses = await asyncio.gather(_ack(client, "coins", user), _ack(client, "shop", user))
        assert [r.status for r in responses] == [200, 200]
        assert await prisma_client.users.find_unique(where={"id": user.id}) is None


async def test_removing_a_service_does_not_leave_deletions_stuck(client, prisma_client, published, monkeypatch):
    user = await prisma_client.users.create(data={"pseudo": "stuck"})
    await _delete(client, user)
    await _ack(client, "coins", user)
    monkeypatch.setattr(settings, "deletion_service_tokens", {"coins": TOKENS["coins"]})

    await _pending(client, "coins")

    assert await prisma_client.users.find_unique(where={"id": user.id}) is None


async def test_invalid_ack(client, user, published):
    await _delete(client, user)

    assert (await _ack(client, "coins", user, "maybe")).status == 400
    assert (await _ack(client, "coins", user, "blocked")).status == 400


async def test_deleted_id_is_never_reused(client, prisma_client, published):
    user = await prisma_client.users.create(data={"pseudo": "highest"})
    await _delete(client, user)
    await _ack(client, "coins", user)
    await _ack(client, "shop", user)
    # Séquence en retard : la prochaine insertion entre en collision et déclenche la réparation.
    existing = await prisma_client.users.create(data={"pseudo": "existing"})
    await prisma_client.execute_raw(
        "SELECT setval(pg_get_serial_sequence('\"users\"', 'id'), $1::bigint, false)", existing.id
    )
    await prisma_client.users.update(where={"id": existing.id}, data={"id": user.id - 1})
    await prisma_client.execute_raw(
        "SELECT setval(pg_get_serial_sequence('\"users\"', 'id'), $1::bigint, false)", user.id - 1
    )

    created = await create_with_sequence_repair(
        prisma_client, "users", lambda: prisma_client.users.create(data={"pseudo": "new"})
    )

    assert created.id > user.id


@pytest.mark.parametrize("tokens", [{"coins": "short"}, {"coins": "a" * 32, "shop": "a" * 32}])
def test_weak_or_shared_tokens_are_refused(tokens):
    with pytest.raises(ValueError):
        Settings(deletion_service_tokens=tokens)
