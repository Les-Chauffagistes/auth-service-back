from prisma import Prisma

from ...jwt import create_onboarding_token
from ..session import Session, open_session
from ..user import get_user_by_id
from .exchange import consume_exchange_code


class InvalidExchangeCodeError(Exception):
    pass


class ExchangeUserNotFoundError(Exception):
    pass


async def redeem_exchange_code(prisma: Prisma, code: str) -> Session | str:
    """Retourne la session ouverte, ou un token d'onboarding (str) pour un wallet sans compte."""
    payload = consume_exchange_code(code)
    if payload is None:
        raise InvalidExchangeCodeError

    if payload["type"] == "onboarding":
        return create_onboarding_token(payload["ln_key"])

    user = await get_user_by_id(prisma, payload["user_id"])
    if user is None:
        raise ExchangeUserNotFoundError
    return await open_session(prisma, user)
