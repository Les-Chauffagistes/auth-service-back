"""Suppression de compte : la demande, puis le suivi des services consommateurs, qui viennent
chercher les suppressions en attente et les confirment (modèle pull)."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from prisma import Prisma
from prisma.enums import deletion_ack_status

from src.settings import settings
from src.v1.jwt import ACCESS_TOKEN_EXPIRE_MINUTES

# Les services vérifient les access tokens localement : publier une suppression avant leur
# expiration laisserait l'utilisateur recréer ses données juste après le ménage.
PUBLICATION_DELAY = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES + 5)


class UnknownDeletionError(Exception):
    pass


@asynccontextmanager
async def _transaction(db: Prisma):
    if db.is_transaction():  # l'appelant gère déjà la transaction
        yield db
        return
    async with db.tx() as tx:
        yield tx


async def request_account_deletion(db: Prisma, user_id: int) -> None:
    """Idempotent : une seconde demande ne repousse pas la première."""
    now = datetime.now(timezone.utc)
    async with _transaction(db) as tx:
        if await tx.users.find_unique(where={"id": user_id}) is None:
            return
        await tx.account_deletions.upsert(
            where={"user_id": user_id},
            data={"create": {"user_id": user_id}, "update": {}},
        )
        await tx.refresh_tokens.update_many(
            where={"user_id": user_id, "revoked_at": None}, data={"revoked_at": now}
        )
        await tx.oauth_codes.delete_many(where={"user_id": user_id})
        await tx.web_session_codes.delete_many(where={"user_id": user_id})


def _publication_limit() -> datetime:
    return datetime.now(timezone.utc) - PUBLICATION_DELAY


async def _lock(tx: Prisma, user_id: int) -> None:
    # Sans ce verrou, deux confirmations simultanées ne se voient pas et aucune ne finalise.
    await tx.query_raw('SELECT user_id FROM account_deletions WHERE user_id = $1::bigint FOR UPDATE', user_id)


async def _finalize_if_complete(tx: Prisma, user_id: int) -> None:
    """À appeler sous verrou."""
    expected = set(settings.deletion_service_tokens)
    if not expected:
        return
    acks = await tx.account_deletion_acks.find_many(
        where={"user_id": user_id, "status": deletion_ack_status.done}
    )
    if not expected <= {ack.service for ack in acks}:
        return
    # Cascade : identités, refresh tokens et codes.
    await tx.users.delete_many(where={"id": user_id})
    await tx.account_deletions.update_many(
        where={"user_id": user_id, "completed_at": None},
        data={"completed_at": datetime.now(timezone.utc)},
    )


async def list_pending_deletions(db: Prisma, service: str) -> list:
    """Suppressions publiées que ce service n'a pas encore confirmées (les bloquées comprises)."""
    deletions = await db.account_deletions.find_many(
        where={"completed_at": None, "requested_at": {"lte": _publication_limit()}},
        include={"acks": True},
        order={"requested_at": "asc"},
    )
    pending = []
    for deletion in deletions:
        done = {ack.service for ack in deletion.acks or [] if ack.status == deletion_ack_status.done}
        if service not in done:
            pending.append(deletion)
        elif set(settings.deletion_service_tokens) <= done:
            # Un service retiré de la configuration après les autres confirmations : plus
            # personne ne confirmera, on finalise ici.
            async with _transaction(db) as tx:
                await _lock(tx, deletion.user_id)
                await _finalize_if_complete(tx, deletion.user_id)
    return pending


async def acknowledge_deletion(
    db: Prisma, user_id: int, service: str, status: deletion_ack_status, reason: str | None = None
) -> None:
    """Lève UnknownDeletionError si la suppression n'existe pas ou n'est pas encore publiée."""
    now = datetime.now(timezone.utc)
    async with _transaction(db) as tx:
        await _lock(tx, user_id)
        deletion = await tx.account_deletions.find_unique(where={"user_id": user_id})
        if deletion is None or deletion.requested_at > _publication_limit():
            raise UnknownDeletionError
        if deletion.completed_at is not None:
            return

        await tx.account_deletion_acks.upsert(
            where={"user_id_service": {"user_id": user_id, "service": service}},
            data={
                "create": {"user_id": user_id, "service": service, "status": status, "reason": reason},
                "update": {"status": status, "reason": reason, "updated_at": now},
            },
        )
        await _finalize_if_complete(tx, user_id)
