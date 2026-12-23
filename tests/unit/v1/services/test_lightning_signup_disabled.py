from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.v1.services.lightning.verify import LightningSignupDisabledError, _resolve_exchange_code


@pytest.mark.asyncio
async def test_exchange_code_is_refused_for_unknown_key():
    prisma = SimpleNamespace(ln_users=SimpleNamespace(find_first=AsyncMock(return_value=None)))

    with pytest.raises(LightningSignupDisabledError):
        await _resolve_exchange_code(prisma, None, "02" + "ab" * 32)


@pytest.mark.asyncio
async def test_exchange_code_still_logs_in_existing_key():
    user = SimpleNamespace(id=42)
    prisma = SimpleNamespace(
        ln_users=SimpleNamespace(find_first=AsyncMock(return_value=SimpleNamespace(users=user)))
    )

    code = await _resolve_exchange_code(prisma, None, "02" + "ab" * 32)

    assert isinstance(code, str)
