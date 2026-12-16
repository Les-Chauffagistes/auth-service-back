from prisma import Prisma

from ..session import Session, open_session
from .login import handle_link, handle_login


async def open_discord_session(prisma: Prisma, code: str, linked_user_id: int | None = None) -> Session:
    """Avec `linked_user_id`, rattache le compte Discord à cet utilisateur ; sinon connecte ou inscrit."""
    if linked_user_id is None:
        user = await handle_login(prisma, code)
    else:
        user = await handle_link(prisma, code, linked_user_id)
    return await open_session(prisma, user)
