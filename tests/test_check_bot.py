from types import SimpleNamespace

import pytest

from scripts.check_bot import render, run_checks
from tests.conftest import make_settings

BASE = "https://bot.example.com"


class FakeBot:
    def __init__(self, *, me_ok=True, webhook_url=f"{BASE}/webhooks/telegram", error=None, pending=0, unreachable=(), commands=3):
        self.me_ok, self.webhook_url, self.error, self.pending = me_ok, webhook_url, error, pending
        self.unreachable, self.commands = set(unreachable), commands

    async def get_me(self):
        if not self.me_ok:
            raise RuntimeError("Unauthorized")
        return SimpleNamespace(username="ethbot")

    async def get_webhook_info(self):
        return SimpleNamespace(url=self.webhook_url, last_error_message=self.error, pending_update_count=self.pending)

    async def get_chat(self, chat_id):
        if chat_id in self.unreachable:
            raise RuntimeError("chat not found")
        return SimpleNamespace(id=chat_id)

    async def get_my_commands(self):
        return [object()] * self.commands


def http(health=(200, {}, '{"status":"ok"}'), miniapp=(200, {"content-security-policy": "default-src 'self'"}, "")):
    async def get(url):
        return health if url.endswith("/health") else miniapp

    return get


def by_name(checks):
    return {c.name: c for c in checks}


@pytest.fixture
def s(tmp_path):
    return make_settings(tmp_path, public_base_url=BASE, admin_ids="999")


async def test_all_green(s):
    checks = await run_checks(s, FakeBot(), http_get=http())
    assert all(c.ok for c in checks), render(checks)
    assert {"Token bot", "Webhook", "Admin 999", "Perintah bot", "GET /health", "Mini app"} <= set(by_name(checks))
    assert "Semua pemeriksaan lolos" in render(checks)


async def test_empty_token_short_circuits(tmp_path):
    checks = await run_checks(make_settings(tmp_path, bot_token=""), FakeBot())
    assert [c.ok for c in checks] == [False]


async def test_rejected_token_stops_early(s):
    checks = await run_checks(s, FakeBot(me_ok=False), http_get=http())
    assert len(checks) == 1 and not checks[0].ok and "ditolak" in checks[0].detail


async def test_wrong_webhook_error_and_backlog_are_reported(s):
    checks = by_name(await run_checks(s, FakeBot(webhook_url="https://old.example.com/x", error="Connection timed out", pending=500), http_get=http()))
    assert not checks["Webhook"].ok and "seharusnya" in checks["Webhook"].detail
    assert not checks["Webhook error terakhir"].ok and not checks["Antrean update"].ok


async def test_unreachable_admin_and_missing_admins(s, tmp_path):
    checks = by_name(await run_checks(s, FakeBot(unreachable={999}), http_get=http()))
    assert not checks["Admin 999"].ok and "/start" in checks["Admin 999"].detail
    none = by_name(await run_checks(make_settings(tmp_path, public_base_url=BASE, admin_ids=""), FakeBot(), http_get=http()))
    assert not none["Admin"].ok


async def test_health_and_miniapp_failures(s):
    bad = http(health=(503, {}, '{"status":"degraded"}'), miniapp=(200, {}, ""))
    checks = by_name(await run_checks(s, FakeBot(), http_get=bad))
    assert not checks["GET /health"].ok and not checks["Mini app"].ok and "TIDAK ADA" in checks["Mini app"].detail

    async def boom(url):
        raise ConnectionError()

    down = by_name(await run_checks(s, FakeBot(), http_get=boom))
    assert not down["GET /health"].ok and not down["Mini app"].ok


async def test_polling_mode_without_public_url(tmp_path):
    s = make_settings(tmp_path, public_base_url="", admin_ids="999")
    ok = by_name(await run_checks(s, FakeBot(webhook_url=""), http_get=http()))
    assert ok["Webhook"].ok and not ok["PUBLIC_BASE_URL"].ok
    stale = by_name(await run_checks(s, FakeBot(webhook_url="https://x/y"), http_get=http()))
    assert not stale["Webhook"].ok


async def test_miniapp_check_skipped_when_feature_off(tmp_path):
    s = make_settings(tmp_path, tier="basic", public_base_url=BASE, admin_ids="999")
    assert "Mini app" not in by_name(await run_checks(s, FakeBot(), http_get=http()))
