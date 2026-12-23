import jwt
import pytest

from src.settings import login_url, public_base_url, settings
from src.v1.jwt import (
    create_access_token,
    create_oauth_request_token,
    create_relay_token,
    decode_access_token,
    decode_oauth_request_token,
    decode_relay_token,
)


def test_relay_token_is_rejected_where_only_access_tokens_are_accepted():
    """bitcoin-service & co. appellent un decode_access_token équivalent : le token d'un relais
    ne doit pas y passer, c'est ce qui le cloisonne sans modifier ces services."""
    token = create_relay_token(1, "alice", "chauffagistes-relay", "relay:settings")

    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token)
    payload = decode_relay_token(token)
    assert payload["scope"] == "relay:settings"
    assert payload["client_id"] == "chauffagistes-relay"


def test_access_token_is_not_a_relay_token():
    with pytest.raises(jwt.InvalidTokenError):
        decode_relay_token(create_access_token(1, "alice"))


def test_tokens_carry_no_audience_claim():
    """Un `aud` casserait tous les consommateurs actuels (decode() sans `audience`)."""
    for token in (create_access_token(1, "a", client_id="c"), create_relay_token(1, "a", "c", "s")):
        assert "aud" not in jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])


def test_access_token_without_client_id_is_unchanged():
    assert "client_id" not in decode_access_token(create_access_token(1, "alice"))


def test_oauth_request_token_roundtrip_and_type_isolation():
    token = create_oauth_request_token({"client_id": "c", "state": "s"})

    assert decode_oauth_request_token(token)["state"] == "s"
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token)
    with pytest.raises(jwt.InvalidTokenError):
        decode_oauth_request_token(create_access_token(1, "a"))


def test_oauth_request_token_is_safe_to_reinject_unencoded_in_a_query():
    token = create_oauth_request_token({"redirect_uri": "http://127.0.0.1:1/callback?a=1&b=2"})

    assert not set(token) & set("&?#= %+")


def test_derived_urls(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", None)
    monkeypatch.setattr(settings, "login_url", None)
    monkeypatch.setattr(settings, "discord_callback_url", "https://api.auth.staging.chauffagistes-btc.fr/discord/callback")

    assert public_base_url() == "https://api.auth.staging.chauffagistes-btc.fr"
    assert login_url() == "https://auth.staging.chauffagistes-btc.fr/login"


def test_explicit_urls_win(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://x.example/")
    monkeypatch.setattr(settings, "login_url", "https://front.example/signin")

    assert public_base_url() == "https://x.example"
    assert login_url() == "https://front.example/signin"
