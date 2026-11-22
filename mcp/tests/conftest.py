import pytest

from health_finwealth import finwealth


@pytest.fixture(autouse=True)
def no_real_finwealth(monkeypatch):
    """Test không bao giờ gọi Finwealth thật (máy chủ chạy test trước khi deploy, .env ở đó có token): test nào cần thì
    tự đặt token + transport giả (xem test_finwealth_costs.fw_server)."""
    monkeypatch.delenv("FINWEALTH_MCP_TOKEN", raising=False)
    finwealth.clear_cache()
    yield
    finwealth.clear_cache()
