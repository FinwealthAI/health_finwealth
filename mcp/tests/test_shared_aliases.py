"""Bảng bí danh chung (comm-radar giữ, health chỉ đọc qua API): gộp với MCP_MEMBER_ALIASES, giữ bản sao khi
comm-radar tắt, che cả tên trong bảng không phải thành viên hồ sơ. Toàn bộ dữ liệu giả; comm-radar giả chạy trên 127.0.0.1."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from health_finwealth.config import Settings
from health_finwealth.mcp_privacy import PrivacyGuard
from health_finwealth.shared_aliases import (SharedAliases, merge_aliases, parse_shared_alias_config,
                                             to_alias_map)
from tests.test_mcp_privacy import _call, pii_family  # noqa: F401  (fixture dùng lại)

TOKEN = "doc-bang-bi-danh-gia-0000000000"


@pytest.fixture
def radar():
    state = {"status": 200, "calls": 0,
             "body": {"entries": [{"alias": "Bố", "names": ["Nguyễn Văn Hùng"]},
                                  {"alias": "Sếp-D", "names": ["Trần Văn Dũng", "anh Dũng"]}], "version": 3}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            state["calls"] += 1
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self.send_response(401)
                self.end_headers()
                return
            if state["status"] != 200:
                self.send_response(state["status"])
                self.end_headers()
                self.wfile.write(b'{"error":"no_table"}')
                return
            payload = json.dumps(state["body"], ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}/internal/aliases"
    state["server"] = server
    yield state
    server.shutdown()
    server.server_close()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_config_off_by_default_and_needs_token(tmp_path):
    assert parse_shared_alias_config({}) is None
    with pytest.raises(ValueError, match="COMM_RADAR_ALIASES_TOKEN"):
        parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": "http://127.0.0.1:8710/internal/aliases"})
    with pytest.raises(ValueError, match="http"):
        parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": "file:///etc/passwd", "COMM_RADAR_ALIASES_TOKEN": TOKEN})
    cfg = parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": "http://127.0.0.1:8710/internal/aliases",
                                     "COMM_RADAR_ALIASES_TOKEN": TOKEN}, default_cache=tmp_path / "c.json")
    assert cfg.cache_file == tmp_path / "c.json" and cfg.ttl_s == 60


def test_from_env_reads_shared_alias_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("COMM_RADAR_ALIASES_URL", "http://127.0.0.1:8710/internal/aliases")
    monkeypatch.setenv("COMM_RADAR_ALIASES_TOKEN", TOKEN)
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "family.db"))
    s = Settings.from_env()
    assert s.shared_aliases is not None and s.shared_aliases.cache_file == tmp_path / "shared-aliases.json"


def test_alias_map_and_merge():
    assert to_alias_map({"entries": [{"alias": "KH-A", "names": ["Anh Hùng", "Hùng"]}, {"alias": "", "names": ["x"]},
                                     {"alias": "B", "names": "không phải mảng"}, {"alias": "C", "names": ["a=b"]}]}) \
        == {"Anh Hùng": "KH-A", "Hùng": "KH-A"}
    assert merge_aliases({"Lê Thị Hoa": "Mẹ", "X": "Y"}, {"Lê Thị Hoa": "Bà nội", "abc12345": "P9"}) \
        == {"Lê Thị Hoa": "Mẹ", "X": "Y", "abc12345": "P9"}  # trùng tên: bảng chung thắng


def test_pull_cache_and_fallback(radar, tmp_path):
    cache = tmp_path / "shared-aliases.json"
    clock = Clock()
    cfg = parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": radar["url"], "COMM_RADAR_ALIASES_TOKEN": TOKEN},
                                    default_cache=cache)
    shared = SharedAliases(cfg, clock=clock)
    assert shared.get() == {"Nguyễn Văn Hùng": "Bố", "Trần Văn Dũng": "Sếp-D", "anh Dũng": "Sếp-D"}
    assert cache.stat().st_mode & 0o777 == 0o600 and shared.status()["version"] == 3
    shared.get()
    assert radar["calls"] == 1  # trong TTL: không hỏi lại

    radar["body"] = {"entries": [{"alias": "Bố", "names": ["Nguyễn Văn Hùng"]}], "version": 4}
    clock.t += 61
    assert shared.get() == {"Nguyễn Văn Hùng": "Bố"}

    # comm-radar báo chưa có bảng / tắt: giữ bản đang có, không ghi đè bản sao
    radar["status"] = 404
    clock.t += 61
    assert shared.get() == {"Nguyễn Văn Hùng": "Bố"}
    assert json.loads(cache.read_text(encoding="utf-8"))["version"] == 4

    # health khởi động lại khi comm-radar vẫn lỗi: đọc bản sao trên đĩa
    assert SharedAliases(cfg).get() == {"Nguyễn Văn Hùng": "Bố"}
    # không có bản sao và comm-radar lỗi: rỗng (chỉ còn MCP_MEMBER_ALIASES)
    bare = parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": radar["url"], "COMM_RADAR_ALIASES_TOKEN": TOKEN},
                                     default_cache=tmp_path / "khong-co.json")
    assert SharedAliases(bare).get() == {}


def test_precedence_shared_then_own_then_real_name():
    """Thứ tự che tên: 1) bảng chung; 2) MCP_MEMBER_ALIASES; 3) không ai đặt bí danh → tên thật. Che ngày sinh, SĐT vẫn giữ."""
    g = PrivacyGuard(
        [{"id": "aaaa1111", "name": "Nguyễn Văn Hùng", "birth_date": "1985-04-12"},
         {"id": "bbbb2222", "name": "Phạm Quốc Bảo", "birth_date": "1990-01-01"},
         {"id": "cccc3333", "name": "Đỗ Minh Khang", "birth_date": "1992-06-07"}],
        shared_aliases={"Nguyễn Văn Hùng": "Bố", "Trần Văn Dũng": "Sếp-D"},
        # bảng riêng đặt bí danh khác cho cùng người (theo id và theo tên): bảng chung vẫn thắng
        custom_aliases={"aaaa1111": "Ông", "Nguyễn Văn Hùng": "Ông", "Trần Văn Dũng": "Chú", "Phạm Quốc Bảo": "Chú Bảo",
                        "abc12345": "P9"},
    )
    out = g.scrub_text("BN Nguyễn Văn Hùng đi khám cùng Trần Văn Dũng; Phạm Quốc Bảo chờ; Đỗ Minh Khang sinh 07/06/1992, "
                       "SĐT 0912345678; Glucose 5,6 mmol/L")
    assert "Bố đi khám cùng Sếp-D" in out, out           # 1) bảng chung, kể cả tên không phải thành viên
    assert "Ông" not in out and "cùng Chú" not in out, out
    assert "Chú Bảo chờ" in out, out                      # 2) không có trong bảng chung → bảng riêng
    assert "Đỗ Minh Khang" in out, out                    # 3) không ai đặt bí danh → tên thật
    assert "07/06/1992" not in out and "0912345678" not in out and "5,6 mmol/L" in out, out
    assert [e.alias for e in g.entries] == ["Bố", "Chú Bảo", "Đỗ Minh Khang"]  # không còn mã tự sinh P1, P2
    assert [e.opaque_id for e in g.entries] == ["p1", "p2", "p3"]
    assert g.extra_names == [("Trần Văn Dũng", "Sếp-D")]  # khoá id không thành "tên"


def test_server_uses_shared_table_in_strict_mode(radar, pii_family, tmp_path):  # noqa: F811
    from health_finwealth import server as srv

    srv._SHARED_ALIASES.clear()
    cfg = parse_shared_alias_config({"COMM_RADAR_ALIASES_URL": radar["url"], "COMM_RADAR_ALIASES_TOKEN": TOKEN},
                                    default_cache=tmp_path / "shared-aliases.json")
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
                        mcp_privacy_mode="strict", shared_aliases=cfg)
    mcp = srv.build_server(settings)
    blob = json.dumps(_call(mcp, "list_family_members"), ensure_ascii=False)
    assert "Nguyễn Văn Hùng" not in blob and "Bố" in blob
    srv._SHARED_ALIASES.clear()
