from types import SimpleNamespace

import pytest

from src.v1.handlers.login import complete_lightning_onboarding


@pytest.mark.asyncio
async def test_complete_onboarding_is_rejected():
    response = await complete_lightning_onboarding(SimpleNamespace())

    assert response.status == 403
