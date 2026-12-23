"""Codes qui ouvrent une session web depuis l'app mobile : l'app ne peut pas poser de cookie dans
le navigateur, elle y ouvre une URL portant un code à usage unique."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe

from prisma import Prisma
from prisma.errors import RecordNotFoundError

from src.v1.services.db_utils import create_with_sequence_repair

WEB_SESSION_CODE_TTL_SECONDS = 60


def _hash(code: str) -> str:
    return sha256(code.encode()).hexdigest()


async def create_web_session_code(db: Prisma, user_id: int) -> str:
    now = datetime.now(timezone.utc)
    await db.web_session_codes.delete_many(where={"expires_at": {"lt": now}})

    code = token_urlsafe(32)
    await create_with_sequence_repair(
        db,
        "web_session_codes",
        lambda: db.web_session_codes.create(
            data={
                "code_hash": _hash(code),
                "user_id": user_id,
                "expires_at": now + timedelta(seconds=WEB_SESSION_CODE_TTL_SECONDS),
            }
        ),
    )
    return code


async def consume_web_session_code(db: Prisma, code: str) -> int | None:
    """Usage unique (DELETE atomique). Retourne l'utilisateur, ou None si inconnu, déjà utilisé ou expiré."""
    try:
        record = await db.web_session_codes.delete(where={"code_hash": _hash(code)})
    except RecordNotFoundError:
        return None
    if record is None:
        return None

    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    return int(record.user_id)
