"""Health nhận bảo hiểm và BHXH từ Ví CHỈ qua MCP (get_health_insurance_data), không mở file của Ví; không ghi bảo hiểm."""
import asyncio
import inspect
from datetime import date

from home_health import homewallet
from home_health.config import Settings
from home_health.server import build_server
from tests.fake_wallet import TOKEN, export_of, serve
from tests.test_homewallet_costs import make_db


def test_one_call_with_bearer_token_then_cached(tmp_path, monkeypatch, request):
    path = make_db(tmp_path / "vi_gia.db")
    fake = serve(monkeypatch, request, lambda: export_of(path))
    monkeypatch.setattr(homewallet, "CACHE_TTL", 60)
    assert homewallet.read(date(2026, 11, 22))["status"] == "ok"
    homewallet.read_terms(date(2026, 11, 22))
    assert len(fake.requests) == 1                                       # một lệnh cho cả ba chỗ, giữ CACHE_TTL giây
    req = fake.requests[0]
    assert req["auth"] == f"Bearer {TOKEN}" and req["version"] == homewallet.MCP_PROTOCOL
    assert req["body"]["method"] == "tools/call" and req["body"]["params"] == {"name": "get_health_insurance_data",
                                                                               "arguments": {}}


def test_wallet_restart_uses_last_good_copy_for_a_while_then_says_so(tmp_path, monkeypatch, request):
    path = make_db(tmp_path / "vi_gia.db")
    fake = serve(monkeypatch, request, lambda: export_of(path))
    monkeypatch.setattr(homewallet, "STALE_MAX", 3600)
    good = homewallet.read(date(2026, 11, 22))
    fake.status = 503                                                    # Ví đang khởi động lại
    out = homewallet.read(date(2026, 11, 22))
    assert out["status"] == "ok" and out["claims"] == good["claims"] and "Đang dùng số đọc được lúc" in out["warning"]
    monkeypatch.setattr(homewallet, "STALE_MAX", 0)                       # quá hạn: báo lỗi, không hiện số cũ
    out = homewallet.read(date(2026, 11, 22))
    assert out["status"] == "error" and out["claims"] == [] and "HTTP 503" in out["error"]
    fake.stop()                                                          # Ví tắt hẳn
    assert "wallet_mcp" in homewallet.read()["error"]


def test_social_needs_config_from_wallet(tmp_path, monkeypatch, request):
    path = make_db(tmp_path / "vi_gia.db")
    serve(monkeypatch, request, lambda: export_of(path, social_config=None))
    out = homewallet.read_social(date(2026, 12, 1))
    assert out["status"] == "error" and "tham số BHXH" in out["error"]


def test_no_direct_access_to_wallet_files():
    src = inspect.getsource(homewallet)
    for banned in ("sqlite3", "wallet-ui.db", "WALLET_DB", "WALLET_CONFIG", "read_text(", "read_bytes(", " open("):
        assert banned not in src, banned


def test_health_mcp_no_longer_writes_insurance_unless_allowed():
    def names(**kw):
        settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha", mcp_privacy_mode="off", **kw)
        return {t.name for t in asyncio.run(build_server(settings).list_tools())}
    default = names()
    assert not {"set_insurance", "update_claim"} & default
    assert {"list_insurance", "list_claims", "get_insurance_terms", "get_social_insurance"} <= default   # vẫn đọc được
    assert {"set_insurance", "update_claim"} <= names(mcp_allow_insurance_write=True)
