"""Grants de /oauth/token."""
from dataclasses import dataclass

from prisma import Prisma
from prisma.models import users

from ...jwt import create_access_token, create_relay_token
from ..user import get_user_by_id
from .clients import OAuthClient
from .codes import consume_authorization_code
from .pkce import verify_s256
from .refresh import issue_refresh_token, rotate_refresh_token


class InvalidGrantError(Exception):
    pass


@dataclass(frozen=True)
class TokenGrant:
    user: users
    access_token: str
    refresh_token: str
    scope: str


def _grant(client: OAuthClient, user: users, scope: str, refresh_token: str) -> TokenGrant:
    if client.token_type == "relay":
        access_token = create_relay_token(user.id, user.pseudo, client.client_id, scope)
    else:
        access_token = create_access_token(user.id, user.pseudo, client_id=client.client_id)
    return TokenGrant(user, access_token, refresh_token, scope)


async def grant_from_authorization_code(
    db: Prisma,
    client: OAuthClient,
    *,
    code: str,
    redirect_uri: str | None,
    code_verifier: str | None,
    device_name: str | None,
) -> TokenGrant:
    record = await consume_authorization_code(db, code)
    # Même erreur pour inconnu / expiré / autre client / mauvais verifier : rien à apprendre à un attaquant.
    if (
        record is None
        or record.client_id != client.client_id
        or record.redirect_uri != redirect_uri
        or not verify_s256(code_verifier, record.code_challenge)
    ):
        raise InvalidGrantError

    user = await get_user_by_id(db, record.user_id)
    if user is None:
        raise InvalidGrantError

    refresh_token = await issue_refresh_token(db, user.id, client.client_id, device_name)
    return _grant(client, user, record.scope, refresh_token)


async def grant_from_refresh_token(db: Prisma, client: OAuthClient, refresh_token: str) -> TokenGrant:
    """Lève jwt.InvalidTokenError / ExpiredSignatureError."""
    user, new_refresh_token = await rotate_refresh_token(db, refresh_token, client.client_id)
    return _grant(client, user, client.default_scope, new_refresh_token)
