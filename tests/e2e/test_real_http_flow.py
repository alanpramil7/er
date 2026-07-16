# pyright: reportAny=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest

pytestmark = pytest.mark.e2e
BASE_URL = "http://127.0.0.1:8000"


def token(*, actor: str = "e2e-analyst", residencies: list[str] | None = None) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": actor,
            "iss": "company-resolver-local",
            "aud": "company-resolver",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "roles": ["search_analyst"],
            "residency_partitions": residencies or ["UK"],
            "classification_ceiling": "INTERNAL",
            "purposes": ["CUSTOMER_SERVICE"],
            "source_systems": ["registry", "kyc", "crm", "payments"],
        },
        Path(".local/keys/dev-private.pem").read_text(),
        algorithm="EdDSA",
    )


def headers(*, actor: str = "e2e-analyst", residencies: list[str] | None = None):
    return {
        "Authorization": f"Bearer {token(actor=actor, residencies=residencies)}",
        "X-Purpose-Code": "CUSTOMER_SERVICE",
    }


def search(client: httpx.Client, query: str, *, actor: str = "e2e-analyst") -> dict:
    response = client.post(
        "/v1/companies:search",
        headers=headers(actor=actor),
        json={"query": query, "limit": 10},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_real_http_search_profile_relationships_and_security() -> None:
    with httpx.Client(base_url=BASE_URL, timeout=20) as client:
        exact = search(client, "reg:00001001", actor="exact")
        assert exact["total"] == 1
        company_id = exact["results"][0]["company_id"]

        alias = search(client, 'alias:"acme banking"', actor="alias")
        assert alias["total"] >= 1

        typo = search(client, "globla trading", actor="typo")
        assert typo["total"] >= 1

        transliteration = search(client, 'name:"Akme Bank"', actor="transliteration")
        assert transliteration["total"] >= 1

        filtered = search(client, "country:GB status:active", actor="filter")
        assert filtered["total"] >= 1
        assert all(item["jurisdiction"] == "GB" for item in filtered["results"])

        profile = client.get(f"/v1/companies/{company_id}", headers=headers(actor="profile"))
        assert profile.status_code == 200
        assert profile.json()["company_id"] == company_id

        subsidiary = alias["results"][0]["company_id"]
        relationships = client.get(
            f"/v1/companies/{subsidiary}/relationships?limit=10",
            headers=headers(actor="relationships"),
        )
        assert relationships.status_code == 200
        assert relationships.json()["items"]

        uk_only = search(client, 'name:"Residency Example Ltd"', actor="residency")
        uk_named = [
            item for item in uk_only["results"] if item["preferred_name"] == "Residency Example Ltd"
        ]
        assert len(uk_named) == 1
        eu_response = client.post(
            "/v1/companies:search",
            headers=headers(actor="eu-residency", residencies=["EU"]),
            json={"query": 'name:"Residency Example Ltd"', "limit": 10},
        )
        assert eu_response.status_code == 200
        eu_named = [
            item
            for item in eu_response.json()["results"]
            if item["preferred_name"] == "Residency Example Ltd"
        ]
        assert len(eu_named) == 1
        hidden_profile = client.get(
            f"/v1/companies/{eu_named[0]['company_id']}",
            headers=headers(actor="cross-residency-denial"),
        )
        assert hidden_profile.status_code == 404

        invalid = client.post(
            "/v1/companies:search",
            headers=headers(actor="invalid-query"),
            json={
                "query": (
                    "name:a name:b name:c name:d name:e name:f name:g name:h name:i "
                    "name:j name:k name:l name:m name:n name:o name:p name:q"
                ),
                "limit": 10,
            },
        )
        assert invalid.status_code == 400
