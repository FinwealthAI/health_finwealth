"""Quy ước MCP nội bộ: MCP_READ_TOKEN chỉ thấy tool đọc (tool ghi KHÔNG được đăng ký), MCP_AUTH_TOKEN đủ quyền."""

import asyncio

import pytest
from starlette.testclient import TestClient

from health_finwealth.config import Settings
from health_finwealth.server import READ_ONLY, TokenAuth, build_server, mcp_asgi

WRITE_TOOLS = {"set_nutrition", "prepare_import", "extract_document", "commit_import", "discard_import",
               "set_insurance", "update_claim"}
FULL, READ = "f" * 40, "r" * 40
HEADERS = {"Accept": "application/json, text/event-stream"}


def _names(mcp):
    return {t.name for t in asyncio.run(mcp.list_tools())}


@pytest.mark.parametrize("mode", ["strict", "off"])
def test_read_only_server_registers_only_read_tools(mode):
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
                        mcp_privacy_mode=mode)
    full, ro = build_server(settings), build_server(settings, read_only=True)
    assert "set_nutrition" in _names(full)
    assert _names(ro) and not (_names(ro) & WRITE_TOOLS)
    for t in asyncio.run(ro.list_tools()):
        assert t.annotations is not None and t.annotations.read_only_hint is True
    assert _names(ro) == {t.name for t in asyncio.run(full.list_tools())
                          if t.annotations and t.annotations.read_only_hint}
    assert not any(name in (ro.instructions or "") for name in WRITE_TOOLS)
    if mode == "strict":
        assert "bí danh" in ro.instructions


@pytest.fixture
def family(tmp_path, monkeypatch):
    from health_finwealth import ledger
    from health_finwealth.store import users

    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-1234", full_name="Chủ nhà", role="admin")


def _tools(client, token):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={**HEADERS, "Authorization": f"Bearer {token}"})
    return r.status_code, ({t["name"] for t in r.json()["result"]["tools"]} if r.status_code == 200 else set())


def test_web_app_routes_by_token(family):
    from health_finwealth.web import app as appmod

    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token=FULL, mcp_read_token=READ,
                        allowed_hosts=["testserver"], mcp_owner="nha", mcp_privacy_mode="strict")
    with TestClient(appmod.build(settings), base_url="http://testserver") as c:
        status, full = _tools(c, FULL)
        assert status == 200 and "set_nutrition" in full
        status, ro = _tools(c, READ)
        assert status == 200 and ro and not (ro & WRITE_TOOLS)
        assert _tools(c, "sai")[0] == 401
        # gọi thẳng tool ghi bằng token đọc: tool không tồn tại trên server chỉ đọc
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                 "params": {"name": "set_nutrition", "arguments": {"member": "p1", "main_meals": 3}}},
                   headers={**HEADERS, "Authorization": f"Bearer {READ}"})
        body = r.json()
        assert "error" in body or body["result"].get("isError") is True
        # web vẫn chạy bình thường
        assert c.get("/dang-nhap").status_code == 200


def test_read_token_only_disables_full_access(family):
    from health_finwealth.web import app as appmod

    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="", mcp_read_token=READ,
                        allowed_hosts=["testserver"], mcp_owner="nha", mcp_privacy_mode="strict")
    with TestClient(appmod.build(settings), base_url="http://testserver") as c:
        assert _tools(c, READ)[0] == 200
        assert _tools(c, "")[0] == 401


def test_cli_http_app_routes_by_token(family):
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token=FULL, mcp_read_token=READ,
                        allowed_hosts=["testserver"], mcp_owner="nha", mcp_privacy_mode="off")
    with TestClient(mcp_asgi(settings), base_url="http://testserver") as c:
        assert "commit_import" in _tools(c, FULL)[1]
        ro = _tools(c, READ)[1]
        assert ro and not (ro & WRITE_TOOLS)
        assert _tools(c, "x")[0] == 401


def test_same_token_for_both_is_rejected():
    with pytest.raises(ValueError, match="phải khác"):
        TokenAuth(object(), "same-token", object(), "same-token")


def test_read_only_annotation_constant_is_read_only():
    assert READ_ONLY.read_only_hint is True


def test_short_read_token_refused():
    with pytest.raises(ValueError, match="≥ 24"):
        TokenAuth(object(), FULL, object(), "1")
