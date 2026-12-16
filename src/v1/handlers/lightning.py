from aiohttp import web
from aiohttp.web_request import Request
from aiohttp.web import json_response
from aiohttp import WSMsgType, WSCloseCode
from chauff_cmn.models import LNCallbackSuccessPayload

from ..auth import resolve_authenticated_user_id
from ..services.lightning.login import create_challenge, LightningProviderAlreadyLinkedError
from ..services.lightning.verify import (
    ChallengeAlreadyUsedError,
    InvalidSignatureError,
    LightningSignupDisabledError,
    MalformedSignaturePayloadError,
    SignatureVerificationUnavailableError,
    UnknownChallengeError,
    complete_challenge,
    is_challenge_pending,
)
from ..app import routes

_ws_registry: dict[str, web.WebSocketResponse] = {}

SIGNUP_DISABLED_REASON = "Lightning signups are disabled"


async def close_lightning_websockets(app: web.Application) -> None:
    """Ferme les WebSockets Lightning ouvertes pour ne pas bloquer l'arret gracieux
    du serveur (aiohttp attend sinon jusqu'a shutdown_timeout que ces connexions
    se terminent d'elles-memes, ce qui depasse le delai de grace de Docker)."""
    for ws in list(_ws_registry.values()):
        if not ws.closed:
            await ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server shutdown")


@routes.get("/lightning/challenge")
async def get_challenge(request: Request):
    flow = request.query.get("flow", "login")
    if flow not in ("login", "link"):
        return json_response({"error": "Invalid flow"}, status=400)

    linked_user_id = None
    if flow == "link":
        linked_user_id = resolve_authenticated_user_id(request)
        if linked_user_id is None:
            return json_response({"error": "Unauthorized"}, status=401)

    return json_response(await create_challenge(request.app["prisma"], linked_user_id))


@routes.get("/lightning/ws")
async def lightning_ws(request: Request):
    k1 = request.query.get("k1", "")
    if not k1:
        return json_response({"status": "ERROR", "reason": "missing k1"}, status=400)

    if not await is_challenge_pending(request.app["prisma"], k1):
        return json_response({"status": "ERROR", "reason": "invalid k1"}, status=400)

    ws = web.WebSocketResponse()
    await ws.prepare(request)

    existing = _ws_registry.get(k1)
    if existing is not None and not existing.closed:
        await existing.close()
    _ws_registry[k1] = ws

    try:
        async for msg in ws:
            if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        _ws_registry.pop(k1, None)

    return ws


async def _notify_browser(k1: str, message: dict) -> None:
    ws = _ws_registry.pop(k1, None)
    if ws is not None and not ws.closed:
        await ws.send_json(message)
        await ws.close()


def _lnurl_error(reason: str, status: int):
    return json_response({"status": "ERROR", "reason": reason}, status=status)


@routes.get("/lightning/verify")
async def verify_challenge(request: Request):
    k1 = request.query.get("k1", "")
    sig = request.query.get("sig", "")
    key = request.query.get("key", "")

    if not k1 or not sig or not key:
        return _lnurl_error("missing k1, sig or key", 400)

    try:
        code = await complete_challenge(request.app["prisma"], k1, sig, key)
    except UnknownChallengeError:
        return _lnurl_error("unknown k1", 400)
    except ChallengeAlreadyUsedError:
        return _lnurl_error("k1 already used", 409)
    except MalformedSignaturePayloadError:
        return _lnurl_error("invalid hex payload", 400)
    except SignatureVerificationUnavailableError as exc:
        return _lnurl_error(str(exc), 500)
    except InvalidSignatureError:
        return _lnurl_error("invalid signature", 401)
    except LightningProviderAlreadyLinkedError as exc:
        return _lnurl_error(str(exc), 409)
    except ValueError as exc:
        return _lnurl_error(str(exc), 404)
    except LightningSignupDisabledError:
        await _notify_browser(k1, {"status": "ERROR", "reason": SIGNUP_DISABLED_REASON})
        return _lnurl_error(SIGNUP_DISABLED_REASON, 403)

    await _notify_browser(k1, LNCallbackSuccessPayload(status="OK", code=code).model_dump())
    return json_response({"status": "OK"})
