import pytest


@pytest.fixture(autouse=True)
def no_real_finwealth(monkeypatch):
    """Test không bao giờ đọc file Finwealth thật (máy chủ chạy test trước khi deploy, file thật nằm ở chỗ mặc định): test
    nào cần thì tự dựng file giả (xem test_finwealth_costs.fw_server)."""
    monkeypatch.setenv("FINWEALTH_DB", "off")
    yield
