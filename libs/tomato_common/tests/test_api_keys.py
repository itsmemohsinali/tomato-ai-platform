import base64
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tomato_common.api_keys import (
    API_KEY_PREFIX,
    ApiKeyClaims,
    ApiKeySigner,
    ApiKeyVerificationError,
    ApiKeyVerifier,
    generate_signing_keypair,
)

ISSUER = "tomato-control-plane"
CLAIMS = ApiKeyClaims(key_id="key-1", org_id="org-1", team_id="team-1")


@pytest.fixture
def keypair() -> tuple[str, str]:
    return generate_signing_keypair()


@pytest.fixture
def signer(keypair: tuple[str, str]) -> ApiKeySigner:
    return ApiKeySigner(private_key=keypair[0], key_id="k1", issuer=ISSUER)


@pytest.fixture
def verifier(keypair: tuple[str, str]) -> ApiKeyVerifier:
    return ApiKeyVerifier(public_keys={"k1": keypair[1]}, issuer=ISSUER)


def _issue(signer: ApiKeySigner, issued_at: datetime | None = None, days: int = 30) -> str:
    return signer.issue(CLAIMS, issued_at or datetime.now(UTC), timedelta(days=days))


def test_issued_key_round_trips_to_same_claims(
    signer: ApiKeySigner, verifier: ApiKeyVerifier
) -> None:
    api_key = _issue(signer)

    assert api_key.startswith(API_KEY_PREFIX)
    assert verifier.verify(api_key) == CLAIMS


def test_key_without_prefix_is_rejected(signer: ApiKeySigner, verifier: ApiKeyVerifier) -> None:
    api_key = _issue(signer).removeprefix(API_KEY_PREFIX)

    with pytest.raises(ApiKeyVerificationError, match="unknown format"):
        verifier.verify(api_key)


def test_expired_key_is_rejected(signer: ApiKeySigner, verifier: ApiKeyVerifier) -> None:
    api_key = _issue(signer, issued_at=datetime.now(UTC) - timedelta(days=10), days=1)

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(api_key)


def test_key_from_unknown_signing_key_is_rejected(verifier: ApiKeyVerifier) -> None:
    other_private, _ = generate_signing_keypair()
    foreign_signer = ApiKeySigner(private_key=other_private, key_id="k1", issuer=ISSUER)

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(_issue(foreign_signer))


def test_key_with_unknown_kid_is_rejected(
    keypair: tuple[str, str], verifier: ApiKeyVerifier
) -> None:
    rotated_signer = ApiKeySigner(private_key=keypair[0], key_id="k2", issuer=ISSUER)

    with pytest.raises(ApiKeyVerificationError, match="unknown key"):
        verifier.verify(_issue(rotated_signer))


def test_key_from_other_issuer_is_rejected(
    keypair: tuple[str, str], verifier: ApiKeyVerifier
) -> None:
    other_issuer_signer = ApiKeySigner(private_key=keypair[0], key_id="k1", issuer="someone-else")

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(_issue(other_issuer_signer))


def test_tampered_payload_is_rejected(signer: ApiKeySigner, verifier: ApiKeyVerifier) -> None:
    header, payload, signature = _issue(signer).removeprefix(API_KEY_PREFIX).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["team"] = "team-2"
    forged_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(API_KEY_PREFIX + f"{header}.{forged_payload}.{signature}")


def test_unsigned_alg_none_token_is_rejected(verifier: ApiKeyVerifier) -> None:
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "iss": ISSUER,
            "aud": "tomato-gateway",
            "sub": "key-1",
            "org": "org-1",
            "team": "team-1",
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(days=1),
        },
        key=None,
        algorithm="none",
        headers={"kid": "k1"},
    )

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(API_KEY_PREFIX + token)


def test_hmac_token_signed_with_public_key_is_rejected(
    keypair: tuple[str, str], verifier: ApiKeyVerifier
) -> None:
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "iss": ISSUER,
            "aud": "tomato-gateway",
            "sub": "key-1",
            "org": "org-1",
            "team": "team-1",
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(days=1),
        },
        key=keypair[1],
        algorithm="HS256",
        headers={"kid": "k1"},
    )

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(API_KEY_PREFIX + token)


def test_garbage_key_is_rejected(verifier: ApiKeyVerifier) -> None:
    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(API_KEY_PREFIX + "not-a-jwt")


def _signed_with_claims(keypair: tuple[str, str], **overrides: object) -> str:
    """Sign arbitrary claims with the real key, to test claim checks beyond the signature."""
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": "tomato-gateway",
        "sub": "key-1",
        "jti": "key-1",
        "org": "org-1",
        "team": "team-1",
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(days=1),
    }
    claims.update(overrides)
    private_key = Ed25519PrivateKey.from_private_bytes(
        base64.urlsafe_b64decode(keypair[0] + "=" * (-len(keypair[0]) % 4))
    )
    token = jwt.encode(
        {key: value for key, value in claims.items() if value is not None},
        key=private_key,
        algorithm="EdDSA",
        headers={"kid": "k1"},
    )
    return API_KEY_PREFIX + token


def test_correctly_signed_claims_helper_is_accepted(
    keypair: tuple[str, str], verifier: ApiKeyVerifier
) -> None:
    assert verifier.verify(_signed_with_claims(keypair)) == CLAIMS


def test_key_for_another_audience_is_rejected(
    keypair: tuple[str, str], verifier: ApiKeyVerifier
) -> None:
    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(_signed_with_claims(keypair, aud="tomato-admin"))


def test_key_not_yet_valid_is_rejected(keypair: tuple[str, str], verifier: ApiKeyVerifier) -> None:
    starts = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(_signed_with_claims(keypair, nbf=starts, iat=starts))


@pytest.mark.parametrize("missing", ["team", "org", "sub", "exp", "aud"])
def test_key_missing_a_required_claim_is_rejected(
    keypair: tuple[str, str], verifier: ApiKeyVerifier, missing: str
) -> None:
    with pytest.raises(ApiKeyVerificationError):
        verifier.verify(_signed_with_claims(keypair, **{missing: None}))
