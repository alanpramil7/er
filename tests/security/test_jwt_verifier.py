from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest

from company_resolver.adapters.identity.jwt_verifier import JwtIdentityVerifier
from company_resolver.modules.authorization import AuthenticationFailed, Classification


def _keys() -> tuple[str, str]:
    private_key = Path(".local/keys/dev-private.pem").read_text()
    public_key = Path(".local/keys/dev-public.pem").read_text()
    return private_key, public_key


def test_verifies_signed_identity_claims() -> None:
    private_key, public_key = _keys()
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": "analyst-1",
            "iss": "company-resolver-local",
            "aud": "company-resolver",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "roles": ["analyst"],
            "residency_partitions": ["UK"],
            "classification_ceiling": "INTERNAL",
            "purposes": ["CUSTOMER_SERVICE"],
            "source_systems": ["crm"],
        },
        private_key,
        algorithm="EdDSA",
    )

    principal = JwtIdentityVerifier(
        public_key=public_key,
        issuer="company-resolver-local",
        audience="company-resolver",
    ).verify(token)

    assert principal.actor_id == "analyst-1"
    assert principal.classification_ceiling is Classification.INTERNAL


def test_rejects_expired_or_wrong_audience_token() -> None:
    private_key, public_key = _keys()
    now = datetime.now(UTC)
    verifier = JwtIdentityVerifier(
        public_key=public_key,
        issuer="company-resolver-local",
        audience="company-resolver",
    )
    token = jwt.encode(
        {
            "sub": "analyst-1",
            "iss": "company-resolver-local",
            "aud": "wrong-audience",
            "iat": now - timedelta(minutes=10),
            "exp": now - timedelta(minutes=5),
            "roles": ["analyst"],
            "residency_partitions": ["UK"],
            "classification_ceiling": "INTERNAL",
            "purposes": ["CUSTOMER_SERVICE"],
            "source_systems": [],
        },
        private_key,
        algorithm="EdDSA",
    )

    with pytest.raises(AuthenticationFailed):
        verifier.verify(token)
