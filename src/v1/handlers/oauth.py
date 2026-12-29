"""Serveur d'autorisation OAuth2 (code + PKCE S256) pour l'app mobile et les relais auto-hébergés.

Aucun cookie n'est posé par /oauth/token : ces clients ne peuvent pas porter les cookies
Secure/SameSite=None du domaine auth. La session cookie du navigateur ne sert qu'à /oauth/authorize.
"""
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import jwt
from aiohttp.web import Response, json_response
from aiohttp.web_request import Request

from src.middlewares.cors import ALLOWED_ORIGINS
from src.settings import consent_url, front_url, login_url, public_base_url

from ..app import routes
from ..auth import extract_access_token, resolve_authenticated_user_id
from ..cookie import ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME, set_cookie_and_redirect
from ..jwt import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    create_consent_token,
    create_oauth_request_token,
    decode_access_token,
    decode_consent_token,
    decode_oauth_request_token,
)
from ..services.account_deletion.guard import AccountDeletionPendingError
from ..services.oauth.clients import MOBILE_CLIENT_ID, get_client
from ..services.oauth.codes import create_authorization_code
from ..services.oauth.pkce import is_valid_code_challenge
from ..services.oauth.refresh import list_devices, revoke_device, revoke_refresh_token
from ..services.oauth.tokens import InvalidGrantError, TokenGrant, grant_from_authorization_code, grant_from_refresh_token
from ..services.oauth.web_session import WEB_SESSION_CODE_TTL_SECONDS, consume_web_session_code, create_web_session_code
from ..services.session import Session, open_session, refresh_session
from ..services.user import get_user_by_id

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_AUTHORIZE_PARAMS = ("response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge", "code_challenge_method")


def _found(location: str) -> Response:
    # Response(302) plutôt que HTTPFound : aiohttp déprécie le fait de *retourner* une exception HTTP.
    return Response(status=302, headers={"Location": location, **_NO_STORE})


def _token_error(error: str, description: str | None = None, status: int = 400):
    body = {"error": error}
    if description:
        body["error_description"] = description
    return json_response(body, status=status, headers=_NO_STORE)


def _redirect_params_url(redirect_uri: str, params: dict[str, str | None]) -> str:
    parts = urlsplit(redirect_uri)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query.extend((k, v) for k, v in params.items() if v is not None)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _redirect_with(redirect_uri: str, params: dict[str, str | None]):
    return _found(_redirect_params_url(redirect_uri, params))


async def _silent_web_session(request: Request) -> Session | None:
    """Le cookie d'accès web ne vit que 15 min : sans ce renouvellement, le SSO ne servirait quasiment jamais.
    Retourne la session renouvelée si le refresh cookie est valide."""
    refresh = request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)
    if not refresh:
        return None
    try:
        return await refresh_session(request.app["prisma"], refresh)
    except (jwt.InvalidTokenError, jwt.ExpiredSignatureError):
        return None


async def _authorize(request: Request, params: dict[str, str | None]):
    client = get_client(params.get("client_id"))
    redirect_uri = params.get("redirect_uri")

    # Tant que client_id et redirect_uri ne sont pas validés, on ne redirige JAMAIS (open redirect) :
    # l'erreur est affichée à l'utilisateur.
    if client is None:
        return json_response({"error": "invalid_client"}, status=400, headers=_NO_STORE)
    if not redirect_uri or not client.is_redirect_uri_allowed(redirect_uri):
        return json_response({"error": "invalid_request", "error_description": "invalid redirect_uri"}, status=400, headers=_NO_STORE)

    state = params.get("state")

    def fail(error: str, description: str):
        return _redirect_with(redirect_uri, {"error": error, "error_description": description, "state": state})

    if params.get("response_type") != "code":
        return fail("unsupported_response_type", "response_type must be code")
    if params.get("code_challenge_method") != "S256" or not is_valid_code_challenge(params.get("code_challenge")):
        return fail("invalid_request", "PKCE with code_challenge_method=S256 is required")

    scope = params.get("scope") or client.default_scope
    if not set(scope.split()) <= client.allowed_scopes:
        return fail("invalid_scope", "scope not allowed for this client")

    user_id = resolve_authenticated_user_id(request)
    refreshed = None
    if user_id is None:
        refreshed = await _silent_web_session(request)
        if refreshed is not None:
            user_id = int(refreshed.user.id)

    if user_id is None:
        resume = create_oauth_request_token({k: params.get(k) for k in _AUTHORIZE_PARAMS if params.get(k)})
        return_url = f"{public_base_url()}/oauth/authorize/resume?request={resume}"
        return _found(f"{login_url()}?redirect={quote(return_url, safe=':/?=')}")

    if client.requires_consent:
        # Pas de code tant que l'utilisateur n'a pas cliqué « Autoriser » sur l'écran du front.
        consent = create_consent_token(
            {"client_id": client.client_id, "redirect_uri": redirect_uri, "code_challenge": params["code_challenge"], "scope": scope, "state": state},
            user_id,
        )
        response = _found(f"{consent_url()}?request={consent}")
    else:
        code = await create_authorization_code(
            request.app["prisma"],
            client_id=client.client_id,
            user_id=user_id,
            redirect_uri=redirect_uri,
            code_challenge=params["code_challenge"],  # type: ignore[arg-type]
            scope=scope,
        )
        response = _redirect_with(redirect_uri, {"code": code, "state": state})

    if refreshed is not None:
        # Le refresh cookie a tourné : sans ce Set-Cookie, la session web serait perdue au prochain appel.
        set_cookie_and_redirect(response, refreshed.access_token, refreshed.refresh_token)
    return response


@routes.get("/oauth/authorize")
async def oauth_authorize(request: Request):
    return await _authorize(request, {k: request.query.get(k) for k in _AUTHORIZE_PARAMS})


@routes.get("/oauth/authorize/resume")
async def oauth_authorize_resume(request: Request):
    try:
        params = decode_oauth_request_token(request.query.get("request", ""))
    except jwt.InvalidTokenError:
        return json_response({"error": "invalid_request", "error_description": "authorization request expired"}, status=400, headers=_NO_STORE)
    return await _authorize(request, {k: params.get(k) for k in _AUTHORIZE_PARAMS})


async def _read_form(request: Request) -> dict:
    if request.content_type == "application/json":
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}
    form = await request.post()
    return {k: v for k, v in form.items() if isinstance(v, str)}


def _token_response(grant: TokenGrant):
    return json_response(
        {
            "access_token": grant.access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "refresh_token": grant.refresh_token,
            "scope": grant.scope,
            "user": {"user_id": str(grant.user.id), "pseudo": grant.user.pseudo},
        },
        headers=_NO_STORE,
    )


@routes.post("/oauth/token")
async def oauth_token(request: Request):
    form = await _read_form(request)
    client = get_client(form.get("client_id"))
    if client is None:
        return _token_error("invalid_client", status=401)

    prisma = request.app["prisma"]
    grant_type = form.get("grant_type")

    if grant_type == "authorization_code":
        code = form.get("code")
        if not code:
            return _token_error("invalid_request", "missing code")
        try:
            grant = await grant_from_authorization_code(
                prisma,
                client,
                code=code,
                redirect_uri=form.get("redirect_uri"),
                code_verifier=form.get("code_verifier"),
                device_name=form.get("device_name") or None,
            )
        except (InvalidGrantError, AccountDeletionPendingError):
            return _token_error("invalid_grant")
        return _token_response(grant)

    if grant_type == "refresh_token":
        provided = form.get("refresh_token")
        if not provided:
            return _token_error("invalid_request", "missing refresh_token")
        try:
            grant = await grant_from_refresh_token(prisma, client, provided)
        except (jwt.InvalidTokenError, jwt.ExpiredSignatureError):
            return _token_error("invalid_grant")
        return _token_response(grant)

    return _token_error("unsupported_grant_type")


@routes.post("/oauth/revoke")
async def oauth_revoke(request: Request):
    form = await _read_form(request)
    client = get_client(form.get("client_id"))
    if client is None:
        return _token_error("invalid_client", status=401)

    token = form.get("token")
    if token:
        await revoke_refresh_token(request.app["prisma"], token, client.client_id)
    return json_response({}, headers=_NO_STORE)


# --- Consentement -----------------------------------------------------------------------------
# Appelé par le front (auth.*) avec les cookies de session. POST exige du JSON : un formulaire
# cross-site ne peut pas l'émettre, et un fetch cross-origin passe par un preflight CORS.

def _json_error(error: str, status: int):
    return json_response({"error": error}, status=status, headers=_NO_STORE)


def _origin_is_trusted(request: Request) -> bool:
    origin = request.headers.get("Origin")
    return origin is None or origin in ALLOWED_ORIGINS


def _load_consent(request: Request, token: str):
    """Retourne (claims, client, user_id) ou une réponse d'erreur."""
    user_id = resolve_authenticated_user_id(request)
    if user_id is None:
        return _json_error("unauthorized", 401)
    try:
        claims = decode_consent_token(token)
    except jwt.InvalidTokenError:
        return _json_error("invalid_request", 400)
    if claims.get("uid") != user_id:
        return _json_error("wrong_user", 403)
    client = get_client(claims.get("client_id"))
    if client is None or not client.is_redirect_uri_allowed(claims.get("redirect_uri", "")):
        return _json_error("invalid_request", 400)
    return claims, client, user_id


@routes.get("/oauth/consent")
async def oauth_consent_details(request: Request):
    loaded = _load_consent(request, request.query.get("request", ""))
    if isinstance(loaded, Response):
        return loaded
    claims, client, user_id = loaded

    user = await get_user_by_id(request.app["prisma"], user_id)
    if user is None:
        return _json_error("unauthorized", 401)

    return json_response(
        {
            "client_id": client.client_id,
            "client_name": client.name,
            "scope": claims["scope"],
            "scope_labels": client.scope_labels(claims["scope"]),
            "redirect_host": urlsplit(claims["redirect_uri"]).netloc or urlsplit(claims["redirect_uri"]).scheme,
            "user": {"user_id": str(user.id), "pseudo": user.pseudo},
        },
        headers=_NO_STORE,
    )


@routes.post("/oauth/consent")
async def oauth_consent_decision(request: Request):
    if request.content_type != "application/json" or not _origin_is_trusted(request):
        return _json_error("invalid_request", 400)
    try:
        body = await request.json()
    except ValueError:
        return _json_error("invalid_request", 400)
    if not isinstance(body, dict) or not isinstance(body.get("approve"), bool):
        return _json_error("invalid_request", 400)

    loaded = _load_consent(request, str(body.get("request", "")))
    if isinstance(loaded, Response):
        return loaded
    claims, client, user_id = loaded

    if not body["approve"]:
        redirect = _redirect_params_url(claims["redirect_uri"], {"error": "access_denied", "state": claims.get("state")})
    else:
        code = await create_authorization_code(
            request.app["prisma"],
            client_id=client.client_id,
            user_id=user_id,
            redirect_uri=claims["redirect_uri"],
            code_challenge=claims["code_challenge"],
            scope=claims["scope"],
        )
        redirect = _redirect_params_url(claims["redirect_uri"], {"code": code, "state": claims.get("state")})
    return json_response({"redirect_to": redirect}, headers=_NO_STORE)


# --- Session web ouverte depuis l'app ---------------------------------------------------------

def _mobile_user_id(request: Request) -> int | None:
    """Utilisateur d'un access token de l'app mobile présenté en Bearer. Un cookie web ne suffit pas."""
    if request.cookies.get(ACCESS_TOKEN_COOKIE_NAME):
        return None
    token = extract_access_token(request)
    if not token:
        return None
    try:
        claims = decode_access_token(token)
        if claims.get("client_id") != MOBILE_CLIENT_ID:
            return None
        return int(claims["sub"])
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError):
        return None


@routes.post("/oauth/web-session")
async def oauth_web_session_create(request: Request):
    user_id = _mobile_user_id(request)
    if user_id is None:
        return _json_error("unauthorized", 401)

    code = await create_web_session_code(request.app["prisma"], user_id)
    return json_response({"code": code, "expires_in": WEB_SESSION_CODE_TTL_SECONDS}, headers=_NO_STORE)


@routes.get("/oauth/web-session")
async def oauth_web_session_open(request: Request):
    """Ouvert dans le navigateur. La destination est fixe (accueil du front) : pas d'open redirect.
    Code invalide : même redirection, sans cookie."""
    response = _found(front_url())
    prisma = request.app["prisma"]
    user_id = await consume_web_session_code(prisma, request.query.get("code", ""))
    if user_id is None:
        return response
    user = await get_user_by_id(prisma, user_id)
    if user is None:
        return response
    try:
        session = await open_session(prisma, user)
    except AccountDeletionPendingError:
        return response
    return set_cookie_and_redirect(response, session.access_token, session.refresh_token)


# --- Appareils --------------------------------------------------------------------------------

@routes.get("/oauth/devices")
async def oauth_devices(request: Request):
    user_id = resolve_authenticated_user_id(request)
    if user_id is None:
        return _json_error("unauthorized", 401)

    devices = await list_devices(request.app["prisma"], user_id)
    return json_response(
        {
            "devices": [
                {
                    "family_id": d["family_id"],
                    "client_id": d["client_id"],
                    "client_name": (get_client(d["client_id"]).name if get_client(d["client_id"]) else d["client_id"]),
                    "device_name": d["device_name"],
                    "created_at": d["created_at"].isoformat(),
                    "last_used_at": d["last_used_at"].isoformat(),
                }
                for d in devices
            ]
        },
        headers=_NO_STORE,
    )


@routes.delete("/oauth/devices/{family_id}")
async def oauth_device_revoke(request: Request):
    user_id = resolve_authenticated_user_id(request)
    if user_id is None:
        return _json_error("unauthorized", 401)
    if not _origin_is_trusted(request):
        return _json_error("forbidden", 403)

    if not await revoke_device(request.app["prisma"], user_id, request.match_info["family_id"]):
        return _json_error("not_found", 404)
    return json_response({}, headers=_NO_STORE)
