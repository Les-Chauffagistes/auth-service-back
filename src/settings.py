from typing import Literal
from urllib.parse import urlsplit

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


settings = Settings()  # type: ignore[call-arg]
