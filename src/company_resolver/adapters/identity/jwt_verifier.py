from typing import Any

import jwt

from company_resolver.modules.authorization import (
    AuthenticationFailed,
    Classification,
    Principal,
)


class JwtIdentityVerifier:
    def __init__(self, *, public_key: str, issuer: str, audience: str) -> None:
        self._public_key = public_key
        self._issuer = issuer
        self._audience = audience

    def verify(self, token: str) -> Principal:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._public_key,
                algorithms=["EdDSA"],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["sub", "iss", "aud", "iat", "exp"]},
            )
            return Principal(
                actor_id=str(claims["sub"]),
                roles=frozenset(str(value) for value in claims.get("roles", [])),
                residency_partitions=frozenset(
                    str(value) for value in claims.get("residency_partitions", [])
                ),
                classification_ceiling=Classification[
                    str(claims["classification_ceiling"]).upper()
                ],
                permitted_purposes=frozenset(str(value) for value in claims.get("purposes", [])),
                source_systems=frozenset(str(value) for value in claims.get("source_systems", [])),
            )
        except (jwt.PyJWTError, KeyError, TypeError, ValueError) as error:
            raise AuthenticationFailed("identity token is invalid") from error
