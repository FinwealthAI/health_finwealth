"""App cài lên màn hình chính (Android / iPhone): manifest + icon đúng cỡ, service worker ở gốc không cần đăng nhập và
KHÔNG lưu dữ liệu vào máy, trang nào cũng khai báo manifest + icon iPhone."""
import json
import struct
from pathlib import Path

from starlette.testclient import TestClient

from health_finwealth import ledger

STATIC = Path(__file__).resolve().parents[1] / "health_finwealth" / "web" / "static"


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", data[16:24])


def test_manifest_is_installable_and_icons_match_declared_sizes():
    m = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    assert m["start_url"] == "/" and m["scope"] == "/" and m["display"] == "standalone"
    assert m["name"] and 0 < len(m["short_name"]) <= 12                         # nhãn dưới icon không bị cắt
    purposes = set()
    for icon in m["icons"]:
        path = STATIC / icon["src"].removeprefix("/static/")
        assert path.is_file(), icon["src"]
        if icon["type"] == "image/png":
            w, h = png_size(path)
            assert f"{w}x{h}" == icon["sizes"], icon["src"]
            purposes.add((icon["sizes"], icon["purpose"]))
    # Android cần 192 + 512, và một icon "maskable" để tự cắt theo hình của máy
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes
    assert png_size(STATIC / "icons" / "apple-touch-icon.png") == (180, 180)


def test_service_worker_served_at_root_and_never_stores_records(tmp_path, monkeypatch):
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    assert "caches" not in sw and "indexedDB" not in sw                         # không giữ hồ sơ nào trên điện thoại
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    c = TestClient(appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t",
                                         allowed_hosts=["testserver"])), base_url="http://testserver")
    r = c.get("/sw.js", follow_redirects=False)                                 # chưa đăng nhập vẫn tải được
    assert r.status_code == 200 and r.text == sw
    assert r.headers["content-type"].startswith("text/javascript") and r.headers["cache-control"] == "no-cache"
    assert c.get("/static/manifest.json").json()["short_name"]
    page = c.get("/dang-nhap").text                                             # mọi trang dùng chung base.html
    for needle in ('rel="manifest"', 'rel="apple-touch-icon"', 'name="theme-color"', "apple-mobile-web-app-capable"):
        assert needle in page, needle
