"""Tests for environment configuration, UTC utilities, and UUID utilities."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.ids import new_uuid, new_uuid_str, parse_uuid
from app.core.time import ensure_utc, to_utc_iso, utc_now


class TestSettings:
    def test_defaults_load_secure_localhost_values(self) -> None:
        settings = Settings(_env_file=None)
        assert settings.host == "127.0.0.1"
        assert settings.port == 8000
        assert settings.log_level == "INFO"
        assert settings.sqlite_busy_timeout_ms == 5000
        assert settings.allow_trusted_local_services is False
        assert settings.max_active_enforcement_devices == 5
        assert "http://127.0.0.1:5173" in settings.cors_origins

    def test_env_overrides_and_csv_parsing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TYMORA_ENV", "test")
        monkeypatch.setenv("TYMORA_HOST", "localhost")
        monkeypatch.setenv("TYMORA_PORT", "8081")
        monkeypatch.setenv("TYMORA_LOG_LEVEL", "debug")
        monkeypatch.setenv("TYMORA_CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:4173")
        monkeypatch.setenv("TYMORA_ALLOWED_HOSTS", "localhost:8081,127.0.0.1:8081")
        monkeypatch.setenv("TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES", "3")

        settings = Settings(_env_file=None)
        assert settings.env == "test"
        assert settings.host == "localhost"
        assert settings.port == 8081
        assert settings.log_level == "DEBUG"
        assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:4173"]
        assert settings.allowed_hosts == ["localhost:8081", "127.0.0.1:8081"]
        assert settings.max_active_enforcement_devices == 3

    @pytest.mark.parametrize("bad_host", ["0.0.0.0", "192.168.1.10", "", "example.com"])
    def test_rejects_non_loopback_host(self, bad_host: str) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, host=bad_host)

    @pytest.mark.parametrize("bad_port", [0, -1, 65536])
    def test_rejects_invalid_port(self, bad_port: int) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, port=bad_port)

    @pytest.mark.parametrize("bad_level", ["TRACE", "VERBOSE", ""])
    def test_rejects_invalid_log_level(self, bad_level: str) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, log_level=bad_level)

    @pytest.mark.parametrize(
        "valid_url",
        [
            "sqlite:///./data/tymora.db",
            "sqlite+pysqlite:///./data/tymora.db",
            "sqlite:///:memory:",
            "sqlite:///C:/temp/tymora.db",
        ],
    )
    def test_accepts_valid_sqlite_database_urls_without_rewriting(self, valid_url: str) -> None:
        settings = Settings(_env_file=None, database_url=valid_url)
        assert settings.database_url == valid_url

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "   ",
            "not_a_url",
            "://missing_driver",
            "sqlite://",
            "sqlite:///",
            "sqlite+aiosqlite:///./data/tymora.db",
            "sqlite+aiosqlite:///:memory:",
            "postgresql://user:pass@localhost:5432/tymora",
            "postgresql+psycopg://user:pass@localhost:5432/tymora",
            "mysql+pymysql://user:pass@localhost:3306/tymora",
            "postgresql://user:pass@localhost:notaport/db",
        ],
    )
    def test_rejects_invalid_database_url(self, bad_url: str) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, database_url=bad_url)

    def test_rejects_wildcard_cors_and_allowed_hosts(self) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, cors_origins=["*"])
        with pytest.raises(ValidationError):
            Settings(_env_file=None, allowed_hosts=["*"])

    @pytest.mark.parametrize(
        "bad_limit",
        [0, -1, -100, True, False, 2.5, 5.0, "0", "-5", "abc", "2.5", "5.0", ""],
    )
    def test_rejects_invalid_max_active_enforcement_devices(self, bad_limit: object) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, max_active_enforcement_devices=bad_limit)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_env_limit", ["0", "-1", "abc", "2.5", "5.0", "true", ""])
    def test_rejects_invalid_max_active_enforcement_devices_env(
        self, monkeypatch: pytest.MonkeyPatch, bad_env_limit: str
    ) -> None:
        monkeypatch.setenv("TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES", bad_env_limit)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)


class TestTimeUtilities:
    def test_utc_now_is_timezone_aware_utc(self) -> None:
        now = utc_now()
        assert now.tzinfo == timezone.utc
        assert now.utcoffset() == timedelta(0)

    def test_ensure_utc_converts_aware_datetime_and_rejects_naive(self) -> None:
        ist = timezone(timedelta(hours=5, minutes=30))
        aware = datetime(2026, 12, 19, 15, 30, 0, tzinfo=ist)
        converted = ensure_utc(aware)
        assert converted.tzinfo == timezone.utc
        assert converted.hour == 10
        assert converted.minute == 0

        naive = datetime(2026, 12, 19, 10, 0, 0)
        with pytest.raises(ValueError, match="Naive datetime"):
            ensure_utc(naive)

    def test_to_utc_iso_ends_with_z(self) -> None:
        dt = datetime(2026, 12, 19, 9, 15, 30, tzinfo=timezone.utc)
        assert to_utc_iso(dt) == "2026-12-19T09:15:30Z"


class TestUUIDUtilities:
    def test_new_uuid_and_parse_uuid(self) -> None:
        generated = new_uuid()
        assert isinstance(generated, UUID)
        assert generated.version == 4

        as_str = new_uuid_str()
        parsed = parse_uuid(as_str)
        assert str(parsed) == as_str
        assert parse_uuid(generated) == generated

    @pytest.mark.parametrize("bad_uuid", ["not-a-uuid", "", "12345"])
    def test_parse_uuid_rejects_invalid_strings(self, bad_uuid: str) -> None:
        with pytest.raises(ValueError):
            parse_uuid(bad_uuid)
