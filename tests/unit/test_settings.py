from pathlib import Path

import pytest
from pydantic import ValidationError

from company_resolver.config.settings import Settings


def test_development_settings_allow_local_insecure_opensearch(tmp_path: Path) -> None:
    public_key = tmp_path / "public.pem"
    public_key.write_text("unused-in-unit-test")

    settings = Settings(
        app_env="development",
        jwt_public_key_path=public_key,
        opensearch_security_disabled=True,
    )

    assert settings.app_env == "development"


def test_production_rejects_disabled_opensearch_security(tmp_path: Path) -> None:
    public_key = tmp_path / "public.pem"
    public_key.write_text("unused-in-unit-test")

    with pytest.raises(ValidationError, match="OpenSearch security"):
        Settings(
            app_env="production",
            jwt_public_key_path=public_key,
            opensearch_security_disabled=True,
        )
