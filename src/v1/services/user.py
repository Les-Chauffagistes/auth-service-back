from prisma import Prisma


async def get_user_by_id(prisma: Prisma, user_id:int):
    return await prisma.users.find_unique(where={"id": user_id})

async def get_linked_providers(prisma: Prisma, user_id: int) -> dict:
    has_discord = await prisma.discord_users.find_first(where={"user_id": user_id}) is not None
    has_lightning = await prisma.ln_users.find_first(where={"user_id": user_id}) is not None
    credentials = await prisma.password_users.find_first(where={"user_id": user_id})

    return {
        "discord": has_discord,
        "lightning": has_lightning,
        "credentials": credentials is not None,
        "username": credentials.username if credentials is not None else None,
    }


async def get_users_by_ids(prisma: Prisma, user_ids: list[int]):
    return await prisma.users.find_many(where={"id": {"in": user_ids}})
