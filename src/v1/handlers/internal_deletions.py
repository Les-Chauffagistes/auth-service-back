"""API des services consommateurs, sur le réseau interne. Le token identifie le service."""
from hmac import compare_digest

from aiohttp.web import json_response
from aiohttp.web_request import Request
from prisma.enums import deletion_ack_status

from src.settings import settings

from ..app import routes
from ..services.account_deletion.service import (
    UnknownDeletionError,
    acknowledge_deletion,
    list_pending_deletions,
)

_BEARER_PREFIX = "Bearer "
_MAX_REASON_LENGTH = 500


def _calling_service(request: Request) -> str | None:
    header = request.headers.get("Authorization", "")
    if not header.startswith(_BEARER_PREFIX):
        return None
    provided = header[len(_BEARER_PREFIX):].encode()
    for service, token in settings.deletion_service_tokens.items():
        if compare_digest(provided, token.encode()):
            return service
    return None


@routes.get("/internal/deletions/pending")
async def pending_deletions(request: Request):
    service = _calling_service(request)
    if service is None:
        return json_response({"error": "Unauthorized"}, status=401)

    deletions = await list_pending_deletions(request.app["prisma"], service)
    return json_response(
        {"deletions": [{"user_id": str(d.user_id), "requested_at": d.requested_at.isoformat()} for d in deletions]}
    )


@routes.post("/internal/deletions/{user_id:[0-9]{1,18}}/ack")
async def ack_deletion(request: Request):
    service = _calling_service(request)
    if service is None:
        return json_response({"error": "Unauthorized"}, status=401)

    try:
        body = await request.json()
        status = deletion_ack_status(body["status"])
        reason = body.get("reason")
    except (ValueError, KeyError, TypeError, AttributeError):
        return json_response({"error": "status must be 'done' or 'blocked'"}, status=400)

    if status == deletion_ack_status.blocked and not (isinstance(reason, str) and reason.strip()):
        return json_response({"error": "reason is required when blocked"}, status=400)

    try:
        await acknowledge_deletion(
            request.app["prisma"],
            int(request.match_info["user_id"]),
            service,
            status,
            reason[:_MAX_REASON_LENGTH] if status == deletion_ack_status.blocked else None,
        )
    except UnknownDeletionError:
        return json_response({"error": "Unknown deletion"}, status=404)

    return json_response({})
