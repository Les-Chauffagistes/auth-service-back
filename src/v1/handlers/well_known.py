from aiohttp.web import Response, json_response
from aiohttp.web_request import Request

from src.settings import public_base_url, settings

from ..app import routes
from ..services.oauth.clients import APP_CALLBACK_PATH


@routes.get("/.well-known/apple-app-site-association")
async def apple_app_site_association(_: Request):
    """Universal Links de l'app iOS. Apple exige une réponse directe (pas de redirection) en JSON.
    Sans appID configuré, 404 plutôt qu'un fichier vide qu'Apple mettrait en cache comme invalide."""
    app_ids = [a.strip() for a in settings.apple_app_ids.split(",") if a.strip()]
    if not app_ids:
        return json_response({"error": "not configured"}, status=404)

    return json_response(
        {
            "applinks": {
                "details": [
                    {"appIDs": app_ids, "components": [{"/": APP_CALLBACK_PATH}]},
                ]
            }
        }
    )


@routes.get("/.well-known/oauth-authorization-server")
async def oauth_metadata(_: Request):
    """RFC 8414 : permet à AppAuth (iOS/Android) de découvrir les endpoints."""
    base = public_base_url()
    return json_response(
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }
    )


@routes.get(APP_CALLBACK_PATH)
async def app_callback_fallback(_: Request):
    """Atteint seulement si l'Universal Link n'a pas été intercepté par l'app (ouvert dans Safari)."""
    return Response(
        text="Connexion terminée : vous pouvez retourner dans l'application.",
        content_type="text/plain",
        charset="utf-8",
    )


@routes.get("/.well-known/assetlinks.json")
async def android_asset_links(_: Request):
    """App Links Android pour {base}/oauth/app-callback. 404 tant que package et empreintes ne sont pas configurés."""
    fingerprints = [f.strip() for f in settings.android_cert_fingerprints.split(",") if f.strip()]
    if not settings.android_package_name or not fingerprints:
        return json_response({"error": "not configured"}, status=404)

    return json_response(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.android_package_name,
                    "sha256_cert_fingerprints": fingerprints,
                },
            }
        ]
    )
