"""Team API keys as Ed25519-signed JWTs.

The control plane signs with the private key; gateways verify with public keys only,
so a compromised gateway cannot mint keys.
"""

import base64
from collections.abc import Mapping
from datetime import datetime, timedelta

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import BaseModel, ConfigDict

API_KEY_PREFIX = "tmt_live_"
API_KEY_AUDIENCE = "tomato-gateway"
JWT_ALGORITHM = "EdDSA"
CLOCK_SKEW_SECONDS = 30


class ApiKeyVerificationError(Exception):
    """Raised when an API key is malformed, forged, expired or not meant for the gateway."""


class ApiKeyClaims(BaseModel):
    model_config = ConfigDict(frozen=True)

    key_id: str
    org_id: str
    team_id: str


def _decode_key_bytes(encoded: str) -> bytes:
    return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))


def _encode_key_bytes(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def generate_signing_keypair() -> tuple[str, str]:
    """Return (private_key, public_key) as unpadded base64url raw Ed25519 bytes."""
    private_key = Ed25519PrivateKey.generate()
    private_raw = private_key.private_bytes_raw()
    public_raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return _encode_key_bytes(private_raw), _encode_key_bytes(public_raw)


def public_key_of(private_key: str) -> str:
    """The public half of a private key from `generate_signing_keypair`."""
    public = Ed25519PrivateKey.from_private_bytes(_decode_key_bytes(private_key)).public_key()
    return _encode_key_bytes(public.public_bytes(Encoding.Raw, PublicFormat.Raw))


class ApiKeySigner:
    def __init__(self, private_key: str, key_id: str, issuer: str) -> None:
        self._private_key = Ed25519PrivateKey.from_private_bytes(_decode_key_bytes(private_key))
        self._key_id = key_id
        self._issuer = issuer

    def issue(self, claims: ApiKeyClaims, issued_at: datetime, lifetime: timedelta) -> str:
        payload = {
            "iss": self._issuer,
            "aud": API_KEY_AUDIENCE,
            "sub": claims.key_id,
            "jti": claims.key_id,
            "org": claims.org_id,
            "team": claims.team_id,
            "iat": issued_at,
            "nbf": issued_at,
            "exp": issued_at + lifetime,
        }
        token = jwt.encode(
            payload, self._private_key, algorithm=JWT_ALGORITHM, headers={"kid": self._key_id}
        )
        return API_KEY_PREFIX + token


class ApiKeyVerifier:
    def __init__(self, public_keys: Mapping[str, str], issuer: str) -> None:
        self._public_keys: dict[str, Ed25519PublicKey] = {
            kid: Ed25519PublicKey.from_public_bytes(_decode_key_bytes(encoded))
            for kid, encoded in public_keys.items()
        }
        self._issuer = issuer

    def verify(self, api_key: str) -> ApiKeyClaims:
        if not api_key.startswith(API_KEY_PREFIX):
            raise ApiKeyVerificationError("API key has an unknown format.")
        token = api_key.removeprefix(API_KEY_PREFIX)
        try:
            key_id = jwt.get_unverified_header(token).get("kid")
            public_key = self._public_keys.get(key_id) if isinstance(key_id, str) else None
            if public_key is None:
                raise ApiKeyVerificationError("API key was signed with an unknown key.")
            # The algorithm list is pinned so 'none' and HMAC-confusion tokens are rejected.
            payload = jwt.decode(
                token,
                public_key,
                algorithms=[JWT_ALGORITHM],
                audience=API_KEY_AUDIENCE,
                issuer=self._issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iat", "nbf", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise ApiKeyVerificationError("API key is invalid or expired.") from exc

        try:
            return ApiKeyClaims(
                key_id=payload["sub"], org_id=payload["org"], team_id=payload["team"]
            )
        except (KeyError, ValueError) as exc:
            raise ApiKeyVerificationError("API key is missing required claims.") from exc
