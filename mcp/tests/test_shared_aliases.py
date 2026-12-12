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
        == {"Lê Thị Hoa": "Bà nội", "X": "Y", "abc12345": "P9"}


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


def test_guard_masks_non_member_table_names_in_free_text():
    g = PrivacyGuard(
        [{"id": "aaaa1111", "name": "Nguyễn Văn Hùng", "birth_date": "1985-04-12"},
         {"id": "bbbb2222", "name": "Phạm Quốc Bảo", "birth_date": "1990-01-01"}],
        custom_aliases=merge_aliases({"Nguyễn Văn Hùng": "Bố", "Trần Văn Dũng": "Sếp-D"}, {"abc12345": "P9"}),
    )
    out = g.scrub_text("BN Nguyễn Văn Hùng đi khám cùng Trần Văn Dũng; Phạm Quốc Bảo chờ; Glucose 5,6 mmol/L")
    assert "Trần Văn Dũng" not in out and "Nguyễn Văn Hùng" not in out and "Phạm Quốc Bảo" not in out, out
    assert "Sếp-D" in out and "Bố" in out and "5,6 mmol/L" in out
    # thành viên chưa có bí danh vẫn che bằng P1/P2 như cũ; khoá id không thành "tên"
    assert {e.alias for e in g.entries} == {"Bố", "P1"}
    assert g.extra_names == [("Trần Văn Dũng", "Sếp-D")]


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
