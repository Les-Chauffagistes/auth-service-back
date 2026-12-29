"""Refresh tokens OAuth : rotation à chaque usage, avec détection de rejeu.

Un token déjà utilisé qui revient signifie qu'une copie a fuité (téléphone volé, relais
compromis) : toute la famille est révoquée, le propriétaire légitime doit se reconnecter.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import jwt
from prisma import Prisma

from src.settings import settings
from src.v1.jwt import REFRESH_TOKEN_EXPIRE_DAYS
from src.v1.services.account_deletion.guard import ensure_account_active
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
    await db.refresh_tokens.create(
        data={
            "token_hash": _hash(token),
            "user_id": user_id,
            "expires_at": expires_at,
            "client_id": client_id,
            "family_id": family_id,
            "device_name": device_name,
        }
    )
    return token


async def issue_refresh_token(
    db: Prisma, user_id: int, client_id: str, device_name: str | None = None
) -> str:
    """Démarre une nouvelle famille (une par connexion d'appareil)."""
    await ensure_account_active(db, user_id)
    family_id = str(uuid4())
    return await create_with_sequence_repair(
        db,
        "refresh_tokens",
        lambda: _insert(db, user_id=user_id, client_id=client_id, family_id=family_id, device_name=device_name),
    )


def _within_grace(rotated_at: datetime) -> bool:
    grace = settings.oauth_refresh_grace_seconds
    if grace <= 0:
        return False
    if rotated_at.tzinfo is None:
        rotated_at = rotated_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - rotated_at <= timedelta(seconds=grace)


@asynccontextmanager
async def _family_lock(db: Prisma, family_id: str):
    """Transaction qui sérialise les rotations et révocations d'une même famille.

    Sans ce verrou, une révocation peut passer entre le marquage de l'ancien token et
    l'insertion du nouveau, qui resterait alors actif.
    """
    async def lock(tx: Prisma):
        await tx.execute_raw("SELECT pg_advisory_xact_lock(hashtext($1))", family_id)

    if db.is_transaction():  # l'appelant gère déjà la transaction
        await lock(db)
        yield db
        return

    async with db.tx() as tx:
        await lock(tx)
        yield tx


async def _revoke_locked(tx: Prisma, family_id: str) -> None:
    await tx.refresh_tokens.update_many(
        where={"family_id": family_id, "revoked_at": None},
        data={"revoked_at": datetime.now(timezone.utc)},
    )


async def revoke_family(db: Prisma, family_id: str) -> None:
    async with _family_lock(db, family_id) as tx:
        await _revoke_locked(tx, family_id)


async def rotate_refresh_token(db: Prisma, refresh_token: str, client_id: str):
    """Retourne (user, nouveau_refresh_token). Lève jwt.InvalidTokenError / ExpiredSignatureError."""
    stored = await db.refresh_tokens.find_unique(where={"token_hash": _hash(refresh_token)})

    # Un token d'un autre client (ou historique, client_id NULL) est refusé sans révoquer quoi que ce soit.
    if stored is None or stored.client_id != client_id or stored.family_id is None:
        raise jwt.InvalidTokenError("Invalid refresh token")

    if stored.revoked_at is not None:
        raise jwt.InvalidTokenError("Invalid refresh token")
    await ensure_account_active(db, stored.user_id)

    if stored.rotated_at is not None:
        if not _within_grace(stored.rotated_at):
            await revoke_family(db, stored.family_id)
            raise jwt.InvalidTokenError("Refresh token reuse detected")
        # Réponse probablement perdue côté client : on émet un token frère dans la même famille.
        user = await db.users.find_unique(where={"id": stored.user_id})
        if user is None:
            raise jwt.InvalidTokenError("Unknown user")
        async def insert_sibling() -> str | None:
            async with _family_lock(db, stored.family_id) as tx:
                current = await tx.refresh_tokens.find_unique(where={"id": stored.id})
                if current is None or current.revoked_at is not None:
                    return None
                return await _insert(
                    tx, user_id=stored.user_id, client_id=client_id,
                    family_id=stored.family_id, device_name=stored.device_name,
                )

        sibling = await create_with_sequence_repair(db, "refresh_tokens", insert_sibling)
        if sibling is None:
            raise jwt.InvalidTokenError("Invalid refresh token")
        return user, sibling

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
    # l'autre est traitée comme un rejeu. Marquage et insertion sont atomiques.
    async def claim_and_insert() -> str | None:
        async with _family_lock(db, stored.family_id) as tx:
            claimed = await tx.refresh_tokens.update_many(
                where={"id": stored.id, "rotated_at": None, "revoked_at": None},
                data={"rotated_at": now},
            )
            if claimed == 0:
                # Ne pas lever ici : l'exception annulerait la révocation.
                await _revoke_locked(tx, stored.family_id)
                return None
            return await _insert(
                tx, user_id=stored.user_id, client_id=client_id,
                family_id=stored.family_id, device_name=stored.device_name,
            )

    # La réparation de séquence englobe la transaction : une violation d'unicité l'annule.
    new_token = await create_with_sequence_repair(db, "refresh_tokens", claim_and_insert)
    if new_token is None:
        raise jwt.InvalidTokenError("Refresh token reuse detected")
    return user, new_token


async def revoke_refresh_token(db: Prisma, refresh_token: str, client_id: str) -> None:
    """RFC 7009 : silencieux si le token est inconnu. Révoque toute la famille de l'appareil."""
    stored = await db.refresh_tokens.find_unique(where={"token_hash": _hash(refresh_token)})
    if stored is None or stored.client_id != client_id or stored.family_id is None:
        return
    await revoke_family(db, stored.family_id)


async def list_devices(db: Prisma, user_id: int) -> list[dict]:
    """Une entrée par famille encore active, la plus récemment utilisée d'abord."""
    now = datetime.now(timezone.utc)
    rows = await db.refresh_tokens.find_many(
        where={"user_id": user_id, "client_id": {"not": None}, "family_id": {"not": None}, "revoked_at": None},
        order={"created_at": "asc"},
    )

    families: dict[str, dict] = {}
    for row in rows:
        created_at = row.created_at or now
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        family = families.setdefault(
            row.family_id,
            {"family_id": row.family_id, "client_id": row.client_id, "device_name": row.device_name,
             "created_at": created_at, "last_used_at": created_at, "active": False},
        )
        family["last_used_at"] = max(family["last_used_at"], created_at)
        expires_at = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        if row.rotated_at is None and expires_at > now:
            family["active"] = True  # le dernier maillon n'est ni tourné ni expiré

    active = [f for f in families.values() if f["active"]]
    return sorted(active, key=lambda f: f["last_used_at"], reverse=True)


async def revoke_device(db: Prisma, user_id: int, family_id: str) -> bool:
    """False si la famille n'existe pas ou n'appartient pas à l'utilisateur."""
    owned = await db.refresh_tokens.find_first(where={"family_id": family_id, "user_id": user_id, "client_id": {"not": None}})
    if owned is None:
        return False
    await revoke_family(db, family_id)
    return True
