"""Checks who is allowed to use the chat, from a sign-in token (a JWT).

Works with Amazon Cognito, and with any provider that signs tokens with RSA keys
published at a JWKS address. Settings (in .env, or the Lambda's environment):

    AUTH_ISSUER     the token issuer, for Cognito:
                    https://cognito-idp.<region>.amazonaws.com/<user-pool-id>
    AUTH_CLIENT_ID  the app client id the tokens were issued for
    AUTH_JWKS_URL   optional; defaults to <AUTH_ISSUER>/.well-known/jwks.json

Rules:
- AUTH_ISSUER set: a valid token is required.
- Not set while IS_LOCAL is true: no sign-in is asked for (local development).
- Not set in the cloud: everyone is refused, so a missing setting can't leave
  the chat open by accident.

Either a Cognito ID token or access token is accepted.
"""

import logging
import os
from functools import lru_cache

import jwt
from jwt import PyJWKClient

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """The token is missing or not valid. The message is safe to show."""


def _is_local() -> bool:
    return os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")


def auth_configured() -> bool:
    return bool(os.getenv("AUTH_ISSUER"))


def auth_required() -> bool:
    """False only for local development with no sign-in configured."""
    return auth_configured() or not _is_local()


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    # Keeps the downloaded keys between calls, which matters in a warm Lambda.
    return PyJWKClient(url, cache_keys=True, lifespan=3600)


def _signing_key(token: str):
    issuer = os.environ["AUTH_ISSUER"].rstrip("/")
    url = os.getenv("AUTH_JWKS_URL") or f"{issuer}/.well-known/jwks.json"
    return _jwks_client(url).get_signing_key_from_jwt(token).key


def verify_token(token: str | None) -> dict:
    """
    Returns the token's claims (user id in "sub"), or {} when no sign-in is needed.
    Raises AuthError when one is needed and the token is missing or not valid.
    """
    if not auth_required():
        return {}
    if not auth_configured():
        logger.error("AUTH_ISSUER is not set, so every sign-in is refused")
        raise AuthError("Sign-in is not set up on the server.")
    if not token:
        raise AuthError("Please sign in.")

    issuer = os.environ["AUTH_ISSUER"].rstrip("/")
    try:
        claims = jwt.decode(
            token,
            _signing_key(token),
            algorithms=["RS256"],  # never the token's own choice, so "none" is refused
            issuer=issuer,
            options={"require": ["exp", "iss", "sub"], "verify_aud": False},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Your sign-in has expired. Please sign in again.") from exc
    except jwt.PyJWTError as exc:
        logger.info("Refused a token: %s", exc)
        raise AuthError("Your sign-in isn't valid. Please sign in again.") from exc
    except Exception as exc:  # e.g. the key server can't be reached
        logger.exception("Couldn't check a token")
        raise AuthError("Couldn't check your sign-in. Please try again.") from exc

    # The token must have been issued for this app. Cognito puts the app client in
    # "aud" on ID tokens and in "client_id" on access tokens.
    client_id = os.getenv("AUTH_CLIENT_ID")
    if client_id and client_id not in (claims.get("aud"), claims.get("client_id")):
        raise AuthError("Your sign-in isn't valid for this app.")
    return claims


def bearer_token(header: str | None) -> str | None:
    """The token from an "Authorization: Bearer <token>" header."""
    if header and header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None
