import jwt
from aiohttp.web_request import Request

from .cookie import ACCESS_TOKEN_COOKIE_NAME
from .jwt import decode_access_token

_BEARER_PREFIX = "bearer "


def extract_access_token(request: Request) -> str | None:
    """Access token de la requête : cookie (web) en priorité, sinon `Authorization: Bearer`
    (app native, qui ne peut pas utiliser les cookies Secure/SameSite=None du domaine auth)."""
    cookie_token = request.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    if cookie_token:
        return cookie_token

    header = request.headers.get("Authorization", "")
    if header[: len(_BEARER_PREFIX)].lower() == _BEARER_PREFIX:
        return header[len(_BEARER_PREFIX):].strip() or None

    return None


def resolve_authenticated_user_id(request: Request) -> int | None:
    access_token = extract_access_token(request)
    if not access_token:
        return None

    try:
        payload = decode_access_token(access_token)
    except (jwt.InvalidTokenError, jwt.ExpiredSignatureError):
        return None

    try:
        return int(payload["sub"])
    except (KeyError, ValueError, TypeError):
        return None
