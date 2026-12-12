"""GET /healthz: không cần token hay đăng nhập, chỉ trả "ok" (không lộ dữ liệu) — cả dịch vụ web lẫn `server --http`."""

from starlette.testclient import TestClient

from health_finwealth.config import Settings
from health_finwealth.server import mcp_asgi

SETTINGS = dict(http_host="testserver", http_port=80, mcp_auth_token="t" * 40, allowed_hosts=["testserver"],
                mcp_owner="nha")


def _check(c):
    r = c.get("/healthz")
    assert r.status_code == 200 and r.text == "ok"
    assert r.headers["cache-control"] == "no-store"
    assert c.head("/healthz").status_code == 200
    assert c.post("/healthz").status_code != 200          # chỉ GET/HEAD
    assert c.get("/healthz/x").status_code != 200


def test_healthz_web_app(tmp_path, monkeypatch):
    from health_finwealth import ledger
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with TestClient(appmod.build(Settings(**SETTINGS)), base_url="http://testserver") as c:  # 'with' = lifespan MCP 1 lần
        _check(c)
        # trang thường vẫn cần đăng nhập
        assert c.get("/", follow_redirects=False).status_code in (302, 303, 401)


def test_healthz_mcp_http_server():
    with TestClient(mcp_asgi(Settings(**SETTINGS)), base_url="http://testserver") as c:
        _check(c)
        # /mcp vẫn cần token
        assert c.post("/mcp", json={}).status_code == 401
