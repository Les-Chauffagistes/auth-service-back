"""Traitement d'un challenge LNURL-auth : état en base, signature, puis connexion ou rattachement."""
from prisma import Prisma
from prisma.enums import lnurl_auth_status

from .exchange import create_exchange_code
from .login import authenticate_with_lightning, link_lightning_provider, verify_signature


class UnknownChallengeError(Exception):
    pass


class ChallengeAlreadyUsedError(Exception):
    pass


class MalformedSignaturePayloadError(Exception):
    pass


class SignatureVerificationUnavailableError(Exception):
    pass


class InvalidSignatureError(Exception):
    pass


class LightningSignupDisabledError(Exception):
    pass


async def is_challenge_pending(db: Prisma, k1: str) -> bool:
    challenge = await db.lnurl_auth.find_unique(where={"k1": k1})
    return challenge is not None and challenge.status == lnurl_auth_status.pending


def _check_signature(k1: str, sig: str, key: str) -> None:
    try:
        is_valid = verify_signature(k1, sig, key)
    except ValueError as exc:
        raise MalformedSignaturePayloadError from exc
    except RuntimeError as exc:
        raise SignatureVerificationUnavailableError(str(exc)) from exc

    if not is_valid:
        raise InvalidSignatureError


async def _resolve_exchange_code(db: Prisma, linked_user_id: int | None, key: str) -> str:
    if linked_user_id is not None:
        linked_user = await link_lightning_provider(db, linked_user_id, key)
        return create_exchange_code(linked_user.id)

    auth_result = await authenticate_with_lightning(db, key)
    if auth_result[0] == "login":
        return create_exchange_code(auth_result[1].id)
    raise LightningSignupDisabledError


async def _burn_challenge(db: Prisma, k1: str) -> None:
    await db.lnurl_auth.update(where={"k1": k1}, data={"status": lnurl_auth_status.done})


async def complete_challenge(db: Prisma, k1: str, sig: str, key: str) -> str:
    """Retourne le code d'échange destiné au navigateur en attente. Un wallet inconnu brûle
    le challenge (LightningSignupDisabledError) ; les autres erreurs le laissent utilisable."""
    challenge = await db.lnurl_auth.find_unique(where={"k1": k1})
    if challenge is None:
        raise UnknownChallengeError
    if challenge.status != lnurl_auth_status.pending:
        raise ChallengeAlreadyUsedError

    _check_signature(k1, sig, key)

    try:
        code = await _resolve_exchange_code(db, challenge.user_id, key)
    except LightningSignupDisabledError:
        await _burn_challenge(db, k1)
        raise

    await _burn_challenge(db, k1)
    return code
