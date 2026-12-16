from itertools import count

import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.web import Application

from src.v1 import app as _app  # noqa: F401  (enregistre les routes)
from src.v1.app import routes

_pseudo_counter = count()


@pytest_asyncio.fixture(loop_scope="session")
async def client(prisma_client):
    app = Application()
    app.add_routes(routes)
    app["prisma"] = prisma_client
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


@pytest_asyncio.fixture(loop_scope="session")
async def user(prisma_client):
    created = await prisma_client.users.create(data={"pseudo": f"oauth-user-{next(_pseudo_counter)}"})
    try:
        yield created
    finally:
        await prisma_client.users.delete(where={"id": created.id})  # cascade : codes et refresh tokens
