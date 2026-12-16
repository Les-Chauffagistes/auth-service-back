"""Registre des clients OAuth2 (tous publics : pas de secret, la sécurité repose sur PKCE)."""
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

from src.settings import public_base_url

MOBILE_CLIENT_ID = "chauffagistes-mobile"
RELAY_CLIENT_ID = "chauffagistes-relay"

APP_SCOPE = "app"
RELAY_SCOPE = "relay:settings"

SCOPE_LABELS = {
    APP_SCOPE: "Accéder à votre compte Chauffagistes",
    RELAY_SCOPE: "Lire et modifier les réglages de vos mineurs",
}

# Schéma custom : dev (simulateur, sans entitlement ni AASA). Universal Link : prod.
MOBILE_CUSTOM_SCHEME_REDIRECT = "fr.chauffagistes.app://oauth/callback"
APP_CALLBACK_PATH = "/oauth/app-callback"
RELAY_LOOPBACK_PATH = "/callback"


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    name: str
    allowed_scopes: frozenset[str]
    default_scope: str
    # "access" : token complet, identique à celui du web. "relay" : token cloisonné.
    token_type: str
    # Client tiers (relais auto-hébergé) : l'utilisateur doit approuver explicitement, sinon un
    # process local quelconque obtiendrait un token sans qu'il le voie (SSO silencieux).
    requires_consent: bool = False
    exact_redirect_uris: tuple[str, ...] = ()
    allow_loopback_redirect: bool = False

    def scope_labels(self, scope: str) -> list[str]:
        return [SCOPE_LABELS.get(item, item) for item in scope.split()]

    def is_redirect_uri_allowed(self, redirect_uri: str) -> bool:
        if redirect_uri in self.exact_redirect_uris:
            return True
        return self.allow_loopback_redirect and _is_loopback_redirect(redirect_uri)


def _is_loopback_redirect(redirect_uri: str) -> bool:
    """RFC 8252 §7.3 : http://127.0.0.1:<port>/callback ou [::1], port libre, chemin exact.
    "localhost" est refusé : il peut être résolu ailleurs que sur la boucle locale."""
    try:
        parts = urlsplit(redirect_uri)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return False

    if parts.scheme != "http" or host is None or port is None or port == 0:
        return False
    if parts.path != RELAY_LOOPBACK_PATH or parts.query or parts.fragment or parts.username or parts.password:
        return False
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def get_client(client_id: str | None) -> OAuthClient | None:
    if client_id == MOBILE_CLIENT_ID:
        return OAuthClient(
            client_id=MOBILE_CLIENT_ID,
            name="Application Chauffagistes",
            allowed_scopes=frozenset({APP_SCOPE}),
            default_scope=APP_SCOPE,
            token_type="access",
            exact_redirect_uris=(
                MOBILE_CUSTOM_SCHEME_REDIRECT,
                f"{public_base_url()}{APP_CALLBACK_PATH}",
            ),
        )
    if client_id == RELAY_CLIENT_ID:
        return OAuthClient(
            client_id=RELAY_CLIENT_ID,
            name="Relais Chauffagistes",
            requires_consent=True,
            allowed_scopes=frozenset({RELAY_SCOPE}),
            default_scope=RELAY_SCOPE,
            token_type="relay",
            allow_loopback_redirect=True,
        )
    return None
