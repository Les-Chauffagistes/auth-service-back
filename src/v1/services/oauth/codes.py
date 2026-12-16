"""Codes d'autorisation : en base (et non en mémoire comme l'exchange Lightning) pour rester
valides quand l'échange tombe sur un autre réplica que l'autorisation."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe

from prisma import Prisma
from prisma.errors import RecordNotFoundError

from src.v1.services.db_utils import create_with_sequence_repair

AUTHORIZATION_CODE_TTL_SECONDS = 60


def _hash(code: str) -> str:
    return sha256(code.encode()).hexdigest()


async def create_authorization_code(
    db: Prisma,
    *,
    client_id: str,
    user_id: int,
    redirect_uri: str,
    code_challenge: str,
    scope: str,
) -> str:
    now = datetime.now(timezone.utc)
    # Purge opportuniste : évite un job dédié pour une table qui ne reçoit que des lignes de 60 s.
    await db.oauth_codes.delete_many(where={"expires_at": {"lt": now}})

    code = token_urlsafe(32)
    await create_with_sequence_repair(
        db,
        "oauth_codes",
        lambda: db.oauth_codes.create(
            data={
                "code_hash": _hash(code),
                "client_id": client_id,
                "user_id": user_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "scope": scope,
                "expires_at": now + timedelta(seconds=AUTHORIZATION_CODE_TTL_SECONDS),
            }
        ),
    )
    return code


async def consume_authorization_code(db: Prisma, code: str):
    """Usage unique : le DELETE ... RETURNING est atomique, deux échanges concurrents du même
    code ne peuvent pas réussir tous les deux. Retourne None si inconnu, déjà utilisé ou expiré."""
    try:
        record = await db.oauth_codes.delete(where={"code_hash": _hash(code)})
    except RecordNotFoundError:
        return None
    if record is None:
        return None

    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    return record
