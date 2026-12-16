"""Refresh tokens OAuth : rotation à chaque usage, avec détection de rejeu.

Un token déjà utilisé qui revient signifie qu'une copie a fuité (téléphone volé, relais
compromis) : toute la famille est révoquée, le propriétaire légitime doit se reconnecter.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import jwt
from prisma import Prisma

from src.v1.jwt import REFRESH_TOKEN_EXPIRE_DAYS
from src.v1.services.db_utils import create_with_sequence_repair


def _hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def _insert(
    db: Prisma,
    *,
    user_id: int,
    client_id: str,
    family_id: str,
    device_name: str | None,
) -> str:
    token = token_urlsafe(48)
    expires_at = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    await create_with_sequence_repair(
        db,
        "refresh_tokens",
        lambda: db.refresh_tokens.create(
            data={
                "token_hash": _hash(token),
                "user_id": user_id,
                "expires_at": expires_at,
                "client_id": client_id,
                "family_id": family_id,
                "device_name": device_name,
            }
        ),
    )
    return token


async def issue_refresh_token(
    db: Prisma, user_id: int, client_id: str, device_name: str | None = None
) -> str:
    """Démarre une nouvelle famille (une par connexion d'appareil)."""
    return await _insert(
        db, user_id=user_id, client_id=client_id, family_id=str(uuid4()), device_name=device_name
    )


async def revoke_family(db: Prisma, family_id: str) -> None:
    await db.refresh_tokens.update_many(
        where={"family_id": family_id, "revoked_at": None},
        data={"revoked_at": datetime.now(timezone.utc)},
    )


async def rotate_refresh_token(db: Prisma, refresh_token: str, client_id: str):
    """Retourne (user, nouveau_refresh_token). Lève jwt.InvalidTokenError / ExpiredSignatureError."""
    stored = await db.refresh_tokens.find_unique(where={"token_hash": _hash(refresh_token)})

    # Un token d'un autre client (ou historique, client_id NULL) est refusé sans révoquer quoi que ce soit.
    if stored is None or stored.client_id != client_id or stored.family_id is None:
        raise jwt.InvalidTokenError("Invalid refresh token")

    if stored.rotated_at is not None:
        await revoke_family(db, stored.family_id)
        raise jwt.InvalidTokenError("Refresh token reuse detected")

    if stored.revoked_at is not None:
        raise jwt.InvalidTokenError("Invalid refresh token")

    now = datetime.now(timezone.utc)
    expires_at = stored.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        await revoke_family(db, stored.family_id)
        raise jwt.ExpiredSignatureError("Refresh token expired")

    user = await db.users.find_unique(where={"id": stored.user_id})
    if user is None:
        raise jwt.InvalidTokenError("Unknown user")

    # UPDATE conditionnel : de deux rotations concurrentes du même token, une seule passe ;
    # l'autre est traitée comme un rejeu.
    claimed = await db.refresh_tokens.update_many(
        where={"id": stored.id, "rotated_at": None, "revoked_at": None},
        data={"rotated_at": now},
    )
    if claimed == 0:
        await revoke_family(db, stored.family_id)
        raise jwt.InvalidTokenError("Refresh token reuse detected")

    new_token = await _insert(
        db,
        user_id=stored.user_id,
        client_id=client_id,
        family_id=stored.family_id,
        device_name=stored.device_name,
    )
    return user, new_token


async def revoke_refresh_token(db: Prisma, refresh_token: str, client_id: str) -> None:
    """RFC 7009 : silencieux si le token est inconnu. Révoque toute la famille de l'appareil."""
    stored = await db.refresh_tokens.find_unique(where={"token_hash": _hash(refresh_token)})
    if stored is None or stored.client_id != client_id or stored.family_id is None:
        return
    await revoke_family(db, stored.family_id)
