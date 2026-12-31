from aiohttp.web import json_response
from aiohttp.web_request import Request

from src.middlewares.cors import ALLOWED_ORIGINS
from src.settings import settings

from ..app import routes
from ..auth import resolve_authenticated_user_id
from ..cookie import delete_cookies
from ..services.account_deletion.service import request_account_deletion


@routes.delete("/account")
async def delete_account(request: Request):
    user_id = resolve_authenticated_user_id(request)
    if user_id is None:
        return json_response({"error": "Unauthorized"}, status=401)

    origin = request.headers.get("Origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        return json_response({"error": "Forbidden"}, status=403)

    # Sans service consommateur configuré, la demande ne serait jamais finalisée.
    if not settings.deletion_service_tokens:
        return json_response({"error": "Account deletion is not available"}, status=503)

    await request_account_deletion(request.app["prisma"], user_id)

    response = delete_cookies()
    response.set_status(202)
    return response
