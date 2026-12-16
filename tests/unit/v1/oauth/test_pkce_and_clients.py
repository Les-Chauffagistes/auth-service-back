import pytest

from src.v1.services.oauth.clients import (
    MOBILE_CLIENT_ID,
    MOBILE_CUSTOM_SCHEME_REDIRECT,
    RELAY_CLIENT_ID,
    get_client,
)
from src.v1.services.oauth.pkce import compute_s256_challenge, is_valid_code_challenge, verify_s256

# Vecteur de test de la RFC 7636, annexe B
RFC_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
RFC_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_s256_matches_rfc_7636_vector():
    assert compute_s256_challenge(RFC_VERIFIER) == RFC_CHALLENGE
    assert verify_s256(RFC_VERIFIER, RFC_CHALLENGE)


@pytest.mark.parametrize("verifier", [None, "", "too-short", "a" * 129, "é" * 50, "a" * 42 + " "])
def test_verify_rejects_malformed_verifier(verifier):
    assert not verify_s256(verifier, RFC_CHALLENGE)


def test_verify_rejects_wrong_verifier():
    assert not verify_s256("A" * 43, RFC_CHALLENGE)


def test_code_challenge_format():
    assert is_valid_code_challenge(RFC_CHALLENGE)
    assert not is_valid_code_challenge(None)
    assert not is_valid_code_challenge("short")
    assert not is_valid_code_challenge(RFC_CHALLENGE + "=")


def test_unknown_client():
    assert get_client("nope") is None
    assert get_client(None) is None


@pytest.mark.parametrize(
    "redirect_uri",
    [
        MOBILE_CUSTOM_SCHEME_REDIRECT,
        "http://localhost/oauth/app-callback",  # hôte public déduit de DISCORD_CALLBACK_URL du .env.test
    ],
)
def test_mobile_accepts_exact_redirects(redirect_uri):
    assert get_client(MOBILE_CLIENT_ID).is_redirect_uri_allowed(redirect_uri)


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "fr.chauffagistes.app://oauth/callback/",
        "fr.chauffagistes.app://oauth/callback?x=1",
        "fr.chauffagistes.app://evil",
        "https://evil.example/oauth/app-callback",
        "http://127.0.0.1:8123/callback",  # loopback réservé au relais
        "",
    ],
)
def test_mobile_rejects_other_redirects(redirect_uri):
    assert not get_client(MOBILE_CLIENT_ID).is_redirect_uri_allowed(redirect_uri)


@pytest.mark.parametrize(
    "redirect_uri", ["http://127.0.0.1:8123/callback", "http://127.0.0.1:1/callback", "http://[::1]:49152/callback"]
)
def test_relay_accepts_loopback_with_any_port(redirect_uri):
    assert get_client(RELAY_CLIENT_ID).is_redirect_uri_allowed(redirect_uri)


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://localhost:8123/callback",  # nom résolvable ailleurs que sur la boucle locale
        "http://127.0.0.1/callback",  # port obligatoire
        "http://127.0.0.1:0/callback",
        "https://127.0.0.1:8123/callback",
        "http://127.0.0.1:8123/other",
        "http://127.0.0.1:8123/callback?next=http://evil",
        "http://127.0.0.1:8123/callback#frag",
        "http://user:pw@127.0.0.1:8123/callback",
        "http://127.0.0.1.evil.example:8123/callback",
        "http://192.168.1.10:8123/callback",
        "http://127.0.0.1:notaport/callback",
        MOBILE_CUSTOM_SCHEME_REDIRECT,
    ],
)
def test_relay_rejects_everything_else(redirect_uri):
    assert not get_client(RELAY_CLIENT_ID).is_redirect_uri_allowed(redirect_uri)
