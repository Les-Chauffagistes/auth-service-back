from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    lightning_callback_url: str
    jwt_secret: str
    server_port: int = 8080
    database_url: str
    discord_callback_url: str
    discord_client_id: int
    discord_client_secret: str
    domain_name: str
    # "development" est le seul cas où les cookies auth passent en clair (dev sur
    # localhost, sans TLS) — tout le reste (staging/production) doit rester secure.
    environment: Literal["development", "staging", "production"] = "production"
    # Optionnels : dérivés de discord_callback_url (même hôte API) si absents, pour qu'un
    # déploiement sans ces variables continue de démarrer.
    public_base_url: str | None = None
    login_url: str | None = None
    # AppIDs iOS (TEAMID.bundle.id) séparés par des virgules, servis dans l'AASA.
    apple_app_ids: str = ""
    # Android App Links (assetlinks.json) : package + empreintes SHA-256 du certificat, séparées par des virgules.
    android_package_name: str = ""
    android_cert_fingerprints: str = ""
    # 0 = rotation stricte (tout rejeu révoque la famille). > 0 : un token déjà tourné est encore accepté
    # pendant N secondes, pour absorber une réponse perdue côté réseau mobile.
    oauth_refresh_grace_seconds: int = 0
    # Services qui doivent confirmer chaque suppression de compte, avec leur token (JSON :
    # {"coins": "<token>"}). Vide : la suppression de compte est désactivée.
    deletion_service_tokens: dict[str, str] = {}

    @field_validator("deletion_service_tokens")
    @classmethod
    def _tokens_are_strong_and_distinct(cls, tokens: dict[str, str]) -> dict[str, str]:
        if any(len(token) < 32 for token in tokens.values()):
            raise ValueError("chaque token doit faire au moins 32 caractères")
        if len(set(tokens.values())) != len(tokens):
            raise ValueError("chaque service doit avoir son propre token")
        return tokens


    model_config = {"env_file": ".env", "extra": "allow"}


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def public_base_url() -> str:
    """Origine publique de ce service (celle qu'atteint le navigateur de l'utilisateur)."""
    return (settings.public_base_url or _origin(settings.discord_callback_url)).rstrip("/")


def login_url() -> str:
    """Page de login du front : api.auth.<domaine> -> auth.<domaine>."""
    if settings.login_url:
        return settings.login_url
    parts = urlsplit(public_base_url())
    host = parts.netloc.removeprefix("api.")
    return f"{parts.scheme}://{host}/login"


def front_url() -> str:
    """Accueil du front (page du compte), sur la même origine que la page de login."""
    return f"{_origin(login_url())}/"


def consent_url() -> str:
    """Écran de consentement du front, à côté de la page de login."""
    parts = urlsplit(login_url())
    return f"{parts.scheme}://{parts.netloc}/consent"


settings = Settings()  # type: ignore[call-arg]
