import pytest

from app.config import ConfigError, Settings, load_settings
from tests.conftest import make_settings


@pytest.mark.parametrize(
    "tier,expected",
    [
        ("basic", ["shop"]),
        ("pro", ["shop", "service_orders", "ai"]),
        ("flagship", ["shop", "service_orders", "ai", "miniapp", "loyalty"]),
        ("custom", []),
    ],
)
def test_tier_presets(tier, expected):
    assert make_settings(tier=tier).features.enabled() == expected


def test_explicit_flag_overrides_tier():
    f = make_settings(tier="basic", feature_ai=True, feature_shop=False).features
    assert f.ai and not f.shop


def test_custom_tier_enables_only_flags():
    f = make_settings(tier="custom", feature_miniapp=True).features
    assert f.enabled() == ["miniapp"]


def test_admin_ids_parsed_and_invalid_rejected():
    assert make_settings(admin_ids="1, 2,,3").admin_id_set == {1, 2, 3}
    with pytest.raises(ConfigError):
        load_settings(_env_file=None, admin_ids="abc")


def test_unknown_provider_rejected():
    with pytest.raises(ConfigError):
        load_settings(_env_file=None, payment_providers="mock,bitcoin")


def test_prod_rejects_mock_provider_and_weak_secrets():
    with pytest.raises(ConfigError) as exc:
        load_settings(_env_file=None, app_env="prod", payment_providers="mock", bot_token="1:x")
    assert "mock" in str(exc.value)
    with pytest.raises(ConfigError):
        load_settings(
            _env_file=None, app_env="prod", payment_providers="stars", bot_token="1:x",
            telegram_webhook_secret="short", admin_api_token="x" * 30, public_base_url="https://a.b",
        )
    with pytest.raises(ConfigError):
        load_settings(
            _env_file=None, app_env="prod", payment_providers="stars", bot_token="1:x",
            telegram_webhook_secret="s" * 20, admin_api_token="x" * 30, public_base_url="http://a.b",
        )


def test_prod_valid_config_ok():
    s = load_settings(
        _env_file=None, app_env="prod", payment_providers="stars,qris", bot_token="1:x",
        telegram_webhook_secret="s" * 20, admin_api_token="x" * 30, payment_hmac_secret="h" * 30,
        public_base_url="https://bot.example.com",
    )
    assert s.is_prod


def test_config_error_never_leaks_secret():
    with pytest.raises(ConfigError) as exc:
        load_settings(_env_file=None, bot_token="123:SUPERSECRETVALUE", order_ttl_minutes=0)
    assert "SUPERSECRETVALUE" not in str(exc.value)


def test_out_of_range_numbers_rejected():
    for kw in ({"order_ttl_minutes": 0}, {"max_order_lines": 999}, {"ai_min_score": 2.0}):
        with pytest.raises(ConfigError):
            load_settings(_env_file=None, **kw)


def test_secret_repr_hidden():
    s = Settings(_env_file=None, bot_token="123:abc")
    assert "123:abc" not in repr(s)


def test_empty_env_values_are_ignored(monkeypatch):
    for k in ("FEATURE_SHOP", "FEATURE_AI", "ADMIN_IDS", "BOT_TOKEN", "PAYMENT_HMAC_SECRET"):
        monkeypatch.setenv(k, "")
    s = Settings(_env_file=None)
    assert s.feature_shop is None and s.admin_id_set == frozenset() and s.features.shop


def test_backend_matches_env(settings):
    import os

    expected = "postgresql" if os.environ.get("TEST_DB") == "postgres" else "sqlite"
    assert settings.database_url.startswith(expected)


async def test_database_dialect_is_what_tests_claim(db):
    from sqlalchemy import text
    import os

    async with db.session() as s:
        if os.environ.get("TEST_DB") == "postgres":
            assert "PostgreSQL" in (await s.scalar(text("select version()")))
        else:
            assert await s.scalar(text("select sqlite_version()"))


def test_check_sqlite_writable_creates_missing_folder_and_rejects_bad_path(tmp_path):
    from app.config import ConfigError
    from app.run import check_sqlite_writable

    check_sqlite_writable("sqlite+aiosqlite:///:memory:")
    check_sqlite_writable("postgresql+asyncpg://u:p@h/db")
    new_dir = tmp_path / "belum" / "ada"
    check_sqlite_writable(f"sqlite+aiosqlite:///{new_dir}/app.db")
    assert new_dir.is_dir()

    blocker = tmp_path / "berkas"
    blocker.write_text("x")
    import pytest

    with pytest.raises(ConfigError):
        check_sqlite_writable(f"sqlite+aiosqlite:///{blocker}/sub/app.db")
