import pytest


@pytest.fixture(autouse=True)
def no_real_finwealth(monkeypatch):
    """Test không bao giờ gọi Ví thật: bỏ token, xoá bộ nhớ đệm. Test nào cần thì bật MCP giả (tests/fake_wallet.serve)."""
    from health_finwealth import finwealth
    monkeypatch.delenv("WALLET_MCP_TOKEN", raising=False)
    for old in ("FINWEALTH_MCP_TOKEN", "FINWEALTH_MCP_URL", "FINWEALTH_OWNER"):
        monkeypatch.delenv(old, raising=False)
    monkeypatch.setenv("WALLET_MCP_URL", "http://127.0.0.1:9/mcp")
    finwealth.clear_cache()
    yield
    finwealth.clear_cache()


@pytest.fixture(autouse=True)
def no_real_drafts(tmp_path, monkeypatch):
    """Test không bao giờ đọc / ghi thư mục bản nháp thật (mcp/drafts: phiếu sức khoẻ thật, đã mã hoá). Test nào cần
    thư mục riêng thì tự đặt lại importer.DRAFT_DIR — chạy sau fixture này nên đè được."""
    from health_finwealth.vn_import import importer
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts-mac-dinh")
    yield
