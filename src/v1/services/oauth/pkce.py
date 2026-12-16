import re
from base64 import urlsafe_b64encode
from hashlib import sha256
from hmac import compare_digest

# RFC 7636 §4.1 / §4.2
_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-_]{43}$")


def is_valid_code_challenge(challenge: str | None) -> bool:
    return bool(challenge) and _CHALLENGE_RE.fullmatch(challenge) is not None


def compute_s256_challenge(verifier: str) -> str:
    return urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def verify_s256(code_verifier: str | None, code_challenge: str) -> bool:
    if not code_verifier or _VERIFIER_RE.fullmatch(code_verifier) is None:
        return False
    return compare_digest(compute_s256_challenge(code_verifier), code_challenge)
