from types import SimpleNamespace

import jwt

from src.v1.auth import resolve_authenticated_user_id


def test_resolve_authenticated_user_id_returns_none_when_cookie_is_missing():
    request = SimpleNamespace(cookies={}, headers={})

    assert resolve_authenticated_user_id(request) is None


def test_resolve_authenticated_user_id_returns_none_when_token_is_invalid(monkeypatch):
    request = SimpleNamespace(cookies={"access_token": "bad-token"})

    def _raise_invalid(_: str):
        raise jwt.InvalidTokenError("invalid")

    monkeypatch.setattr("src.v1.auth.decode_access_token", _raise_invalid)

    assert resolve_authenticated_user_id(request) is None


def test_resolve_authenticated_user_id_returns_none_when_sub_is_not_an_int(monkeypatch):
    request = SimpleNamespace(cookies={"access_token": "token"})
    monkeypatch.setattr("src.v1.auth.decode_access_token", lambda _: {"sub": "abc"})

    assert resolve_authenticated_user_id(request) is None


def test_resolve_authenticated_user_id_returns_int_user_id(monkeypatch):
    request = SimpleNamespace(cookies={"access_token": "token"})
    monkeypatch.setattr("src.v1.auth.decode_access_token", lambda _: {"sub": "42"})

    assert resolve_authenticated_user_id(request) == 42


def test_extract_access_token_prefers_cookie_over_bearer():
    from src.v1.auth import extract_access_token

    request = SimpleNamespace(cookies={"access_token": "from-cookie"}, headers={"Authorization": "Bearer from-header"})

    assert extract_access_token(request) == "from-cookie"


def test_extract_access_token_reads_bearer_header_case_insensitively():
    from src.v1.auth import extract_access_token

    assert extract_access_token(SimpleNamespace(cookies={}, headers={"Authorization": "bearer abc"})) == "abc"
    assert extract_access_token(SimpleNamespace(cookies={}, headers={"Authorization": "Bearer  abc "})) == "abc"


def test_extract_access_token_ignores_other_schemes_and_empty_bearer():
    from src.v1.auth import extract_access_token

    assert extract_access_token(SimpleNamespace(cookies={}, headers={"Authorization": "Basic abc"})) is None
    assert extract_access_token(SimpleNamespace(cookies={}, headers={"Authorization": "Bearer "})) is None
    assert extract_access_token(SimpleNamespace(cookies={}, headers={})) is None


def test_resolve_authenticated_user_id_accepts_a_real_bearer_token():
    from src.v1.jwt import create_access_token

    token = create_access_token(7, "alice", client_id="chauffagistes-mobile")
    request = SimpleNamespace(cookies={}, headers={"Authorization": f"Bearer {token}"})

    assert resolve_authenticated_user_id(request) == 7
