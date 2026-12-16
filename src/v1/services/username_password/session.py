from prisma import Prisma

from ...excpetions import UnkownUserExpcetion
from ..session import Session, open_session
from .login import login_with_username_password
from .register import create_username_password_account, link_username_password_account


async def login_or_register(prisma: Prisma, username: str, password: str) -> Session:
    """Connecte l'utilisateur, ou crée le compte si le nom est inconnu."""
    try:
        user = await login_with_username_password(prisma, username, password)
    except UnkownUserExpcetion:
        user = await create_username_password_account(prisma, username, password)
    return await open_session(prisma, user)


async def link_credentials_to_user(prisma: Prisma, user_id: int, username: str, password: str) -> Session:
    user = await link_username_password_account(prisma, user_id, username, password)
    return await open_session(prisma, user)
