from aiohttp.web_exceptions import HTTPOk
from aiohttp.web_request import Request
from aiohttp.web import json_response

from ..auth import resolve_authenticated_user_id
from ..cookie import set_cookie_and_redirect
from ..services.account_deletion.guard import AccountDeletionPendingError
from ..services.username_password.register import CredentialsProviderAlreadyLinkedError
from ..services.username_password.session import link_credentials_to_user, login_or_register as login_or_register_user
from ..excpetions import UsernameAlreadyInUseException, WrongCredentialsException
from ..models.register import RegisterPayload
from ..app import routes


@routes.post("/login-or-register")
async def login_or_register(request: Request):
    payload = RegisterPayload(**await request.json())
    try:
        session = await login_or_register_user(request.app["prisma"], payload.username, payload.password)
    except UsernameAlreadyInUseException:
        return json_response({"error": "Username already in use"}, status=409)
    except WrongCredentialsException:
        return json_response({"error": "Unknown user or wrong password"}, status=401)
    except AccountDeletionPendingError:
        return json_response({"error": "Account deletion in progress"}, status=403)

    return set_cookie_and_redirect(HTTPOk(), session.access_token, session.refresh_token)


@routes.post("/credentials/link")
async def link_credentials(request: Request):
    linked_user_id = resolve_authenticated_user_id(request)
    if linked_user_id is None:
        return json_response({"error": "Unauthorized"}, status=401)

    payload = RegisterPayload(**await request.json())
    try:
        session = await link_credentials_to_user(
            request.app["prisma"], linked_user_id, payload.username, payload.password
        )
    except UsernameAlreadyInUseException:
        return json_response({"error": "Username already in use"}, status=409)
    except CredentialsProviderAlreadyLinkedError as exc:
        return json_response({"error": str(exc)}, status=409)
    except ValueError as exc:
        return json_response({"error": str(exc)}, status=404)
    except AccountDeletionPendingError:
        return json_response({"error": "Account deletion in progress"}, status=403)

    return set_cookie_and_redirect(HTTPOk(), session.access_token, session.refresh_token)
