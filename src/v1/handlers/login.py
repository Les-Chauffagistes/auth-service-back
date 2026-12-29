import jwt
from aiohttp.web_request import Request
from aiohttp.web import json_response
from chauff_cmn.models import User, ExchangeCodePayload, ExchangeCodeStatus
from ..auth import extract_access_token, resolve_authenticated_user_id
from ..cookie import delete_cookies, set_cookie_and_redirect
from ..jwt import decode_access_token
from ..services.account_deletion.guard import AccountDeletionPendingError
from ..services.lightning.redeem import ExchangeUserNotFoundError, InvalidExchangeCodeError, redeem_exchange_code
from ..services.session import refresh_session
from ..services.user import get_linked_providers as find_linked_providers
from ..app import routes


@routes.get("/me")
async def me(request: Request):
    access_token = extract_access_token(request)

    if not access_token:
        return json_response({"error": "Missing token"}, status=401)

    try:
        payload = decode_access_token(access_token)
    except jwt.ExpiredSignatureError:
        return json_response({"error": "Token expired"}, status=401)
    except jwt.InvalidTokenError:
        return json_response({"error": "Invalid token"}, status=401)

    return json_response(
        User(user_id=payload["sub"], pseudo=payload["pseudo"]).model_dump()
    )


@routes.post("/refresh")
async def refresh_token(request: Request):
    provided_refresh_token = request.cookies.get("refresh_token")

    if not provided_refresh_token:
        try:
            raw_payload = await request.json()
        except ValueError:
            raw_payload = {}
        provided_refresh_token = raw_payload.get("refresh_token")

    if not provided_refresh_token:
        return json_response({"error": "Missing refresh token"}, status=401)

    try:
        session = await refresh_session(request.app["prisma"], provided_refresh_token)
    except jwt.ExpiredSignatureError:
        return json_response({"error": "Refresh token expired"}, status=401)
    except jwt.InvalidTokenError:
        return json_response({"error": "Invalid refresh token"}, status=401)

    return set_cookie_and_redirect(
        json_response({"user_id": str(session.user.id), "pseudo": session.user.pseudo}),
        session.access_token,
        session.refresh_token,
    )


@routes.delete("/logout")
async def logout(_: Request):
    response = delete_cookies()
    return response


@routes.post("/exchange")
async def exchange(request: Request):
    try:
        body: dict = await request.json()
    except ValueError:
        return json_response({"error": "Invalid JSON"}, status=400)

    code = body.get("code")
    if not code:
        return json_response({"error": "Missing code"}, status=400)

    try:
        result = await redeem_exchange_code(request.app["prisma"], code)
    except InvalidExchangeCodeError:
        return json_response({"error": "Invalid or expired code"}, status=401)
    except ExchangeUserNotFoundError:
        return json_response({"error": "User not found"}, status=404)
    except AccountDeletionPendingError:
        return json_response({"error": "Account deletion in progress"}, status=403)

    if isinstance(result, str):
        return json_response(ExchangeCodePayload(
            status=ExchangeCodeStatus.onboarding,
            session_token=result
        ).model_dump(mode="json"))

    return set_cookie_and_redirect(
        json_response(
            ExchangeCodePayload(
                status=ExchangeCodeStatus.logged_in,
                user=User(user_id=str(result.user.id), pseudo=result.user.pseudo),
            ).model_dump(mode="json")
        ),
        result.access_token,
        result.refresh_token,
    )


@routes.post("/lightning/complete")
async def complete_lightning_onboarding(_: Request):
    return json_response({"error": "Lightning signups are disabled"}, status=403)


@routes.get("/providers")
async def get_linked_providers(request: Request):
    if not extract_access_token(request):
        return json_response({"error": "Missing token"}, status=401)

    user_id = resolve_authenticated_user_id(request)
    if user_id is None:
        return json_response({"error": "Invalid token"}, status=401)

    return json_response(await find_linked_providers(request.app["prisma"], user_id))
