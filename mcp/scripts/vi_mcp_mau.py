"""MCP Ví GIẢ để chạy thử Health Finwealth trên bộ dữ liệu mẫu (scripts/tao_db_mau.py) — không dùng với dữ liệu thật.

Trả công cụ get_health_insurance_data từ file vi-mau.json, đúng định dạng MCP của Ví (WalletUIClone/mcp-server.js), chỉ
nghe 127.0.0.1 và chỉ nhận token giả của bộ mẫu. App gọi nó y như gọi Ví thật (FINWEALTH_MCP_URL / FINWEALTH_MCP_TOKEN
trong env.sh của bộ mẫu).

    python3 scripts/vi_mcp_mau.py /tmp/hf-mau/vi-mau.json [--port 8792]
"""
from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tao_db_mau import VI_MAU_PORT, VI_MAU_TOKEN  # noqa: E402

TOOL = "get_health_insurance_data"


def make_handler(data_file: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status: int, body: dict | None = None):
            raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else b""
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if self.path != "/mcp":
                return self._send(404, {"error": "not_found"})
            if self.headers.get("Authorization") != f"Bearer {VI_MAU_TOKEN}":
                return self._send(401, {"error": "invalid_token"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad_json"})
            rid, params = body.get("id"), body.get("params") or {}
            if body.get("method") != "tools/call" or params.get("name") != TOOL:
                return self._send(200, {"jsonrpc": "2.0", "id": rid,
                                        "error": {"code": -32602, "message": f"Không có công cụ {params.get('name')}"}})
            data = json.loads(data_file.read_text(encoding="utf-8"))   # đọc lại mỗi lần: sửa file là thấy ngay
            text = f'<ket_qua_cong_cu ten="{TOOL}">\n{json.dumps(data, ensure_ascii=False)}\n</ket_qua_cong_cu>'
            return self._send(200, {"jsonrpc": "2.0", "id": rid,
                                    "result": {"content": [{"type": "text", "text": text}], "isError": False}})

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="MCP Ví giả cho bộ dữ liệu mẫu.")
    ap.add_argument("data", help="đường dẫn vi-mau.json do tao_db_mau.py tạo")
    ap.add_argument("--port", type=int, default=VI_MAU_PORT)
    args = ap.parse_args(argv)
    data_file = Path(args.data)
    if data_file.name != "vi-mau.json" or not data_file.is_file():
        raise SystemExit("Cần đúng file vi-mau.json do scripts/tao_db_mau.py tạo.")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(data_file))
    print(f"MCP Ví giả: http://127.0.0.1:{args.port}/mcp (Ctrl+C để dừng)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
