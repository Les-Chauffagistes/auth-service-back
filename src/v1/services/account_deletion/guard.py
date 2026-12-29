"""Aucun token ne doit être émis pour un compte en cours de suppression."""
import jwt
from prisma import Prisma


class AccountDeletionPendingError(jwt.InvalidTokenError):
    """Sous-classe d'InvalidTokenError : les chemins de refresh la rejettent sans code dédié."""


async def ensure_account_active(db: Prisma, user_id: int) -> None:
    if await db.account_deletions.find_unique(where={"user_id": user_id}) is not None:
        raise AccountDeletionPendingError("Account deletion in progress")
