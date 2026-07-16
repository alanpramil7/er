from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    database_url: str = "postgresql://resolver_api:resolver_api@127.0.0.1:55432/resolver"
    migration_database_url: str = (
        "postgresql://resolver_admin:resolver_admin@127.0.0.1:55432/resolver"
    )
    worker_database_url: str = (
        "postgresql://resolver_worker:resolver_worker@127.0.0.1:55432/resolver"
    )
    projector_database_url: str = (
        "postgresql://resolver_projector:resolver_projector@127.0.0.1:55432/resolver"
    )

    opensearch_url: str = "http://127.0.0.1:59200"
    opensearch_index_alias: str = "company-search-current"
    opensearch_index_prefix: str = "company-search-v1"
    opensearch_mapping_path: Path = Path("config/search/company-search-v1.json")
    search_ranking_path: Path = Path("config/search/ranking-v1.json")
    search_timeout_ms: int = 1500
    search_candidate_limit: int = 100
    search_rate_limit_per_minute: int = 60
    opensearch_security_disabled: bool = True

    kafka_bootstrap_servers: str = "127.0.0.1:59092"
    kafka_source_topic: str = "source-recorded"
    kafka_canonical_topic: str = "canonical-events"
    kafka_audit_topic: str = "audit-events"
    kafka_dead_letter_topic: str = "dead-letter-events"
    kafka_projector_group: str = "company-search-projector-v1"
    outbox_destination: str = "kafka"
    outbox_batch_size: int = 100
    outbox_poll_interval_seconds: float = 1.0
    outbox_claim_lease_seconds: int = 60
    audit_archive_batch_size: int = 100
    audit_archive_claim_lease_seconds: int = 60
    projection_name: str = "company-search"
    projection_version: str = "company-search-v1"
    projection_batch_size: int = 200

    s3_endpoint_url: str = "http://127.0.0.1:59000"
    s3_access_key: str = "resolver-local"
    s3_secret_key: str = ""
    s3_raw_bucket: str = "company-raw"
    s3_audit_bucket: str = "company-audit"

    jwt_issuer: str = "company-resolver-local"
    jwt_audience: str = "company-resolver"
    jwt_public_key_path: Path = Path(".local/keys/dev-public.pem")
    jwt_private_key_path: Path = Path(".local/keys/dev-private.pem")
    policy_path: Path = Path("config/policy/local-policy.yaml")
    query_hmac_key: str = "replace-for-local-development"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def reject_insecure_production_configuration(self) -> Self:
        if self.app_env == "production" and self.opensearch_security_disabled:
            raise ValueError("OpenSearch security cannot be disabled in production")
        if self.app_env == "production" and self.query_hmac_key == "replace-for-local-development":
            raise ValueError("A production query HMAC key must be configured")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
