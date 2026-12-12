import pytest


@pytest.fixture(autouse=True)
def no_real_homewallet(monkeypatch):
    """Test không bao giờ gọi Ví thật: bỏ token, xoá bộ nhớ đệm. Test nào cần thì bật MCP giả (tests/fake_wallet.serve)."""
    from home_health import homewallet
    monkeypatch.delenv("WALLET_MCP_TOKEN", raising=False)
    monkeypatch.setenv("WALLET_MCP_URL", "http://127.0.0.1:9/mcp")
    homewallet.clear_cache()
    yield
    homewallet.clear_cache()


@pytest.fixture(autouse=True)
def no_real_drafts(tmp_path, monkeypatch):
    """Test không bao giờ đọc / ghi thư mục bản nháp thật (mcp/drafts: phiếu sức khoẻ thật, đã mã hoá). Test nào cần
    thư mục riêng thì tự đặt lại importer.DRAFT_DIR — chạy sau fixture này nên đè được."""
    from home_health.vn_import import importer
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts-mac-dinh")
    yield
