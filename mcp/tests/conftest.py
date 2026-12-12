import pytest


@pytest.fixture(autouse=True)
def no_real_finwealth(monkeypatch):
    """Test không bao giờ đọc file Finwealth thật (máy chủ chạy test trước khi deploy, file thật nằm ở chỗ mặc định): test
    nào cần thì tự dựng file giả (xem test_finwealth_costs.fw_server)."""
    monkeypatch.setenv("FINWEALTH_DB", "off")
    yield


@pytest.fixture(autouse=True)
def no_real_drafts(tmp_path, monkeypatch):
    """Test không bao giờ đọc / ghi thư mục bản nháp thật (mcp/drafts: phiếu sức khoẻ thật, đã mã hoá). Test nào cần
    thư mục riêng thì tự đặt lại importer.DRAFT_DIR — chạy sau fixture này nên đè được."""
    from health_finwealth.vn_import import importer
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts-mac-dinh")
    yield
