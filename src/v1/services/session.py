"""Sessions web : la paire access / refresh token posée ensuite en cookies par les handlers."""
from dataclasses import dataclass

from prisma import Prisma
from prisma.models import users

from ..jwt import create_access_token, create_refresh_token, rotate_refresh_token


@dataclass(frozen=True)
class Session:
    user: users
    access_token: str
    refresh_token: str


async def open_session(prisma: Prisma, user: users) -> Session:
    access_token = create_access_token(user.id, user.pseudo)
    refresh_token = await create_refresh_token(prisma, user.id)
    return Session(user, access_token, refresh_token)


async def refresh_session(prisma: Prisma, refresh_token: str) -> Session:
    """Lève jwt.InvalidTokenError / ExpiredSignatureError."""
    user, new_refresh_token = await rotate_refresh_token(prisma, refresh_token)
    return Session(user, create_access_token(user.id, user.pseudo), new_refresh_token)
