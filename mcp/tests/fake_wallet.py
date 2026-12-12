"""MCP giả của Ví cho test: trả get_health_insurance_data đúng định dạng WalletUIClone/db.js healthExport().

Dữ liệu dựng từ một file SQLite giả trong thư mục tạm của test (cột đúng như Ví), đọc lại ở MỖI lệnh gọi để test
sửa file giữa chừng vẫn thấy. App thật không bao giờ mở file này: nó chỉ gọi MCP."""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from health_finwealth import finwealth

TOKEN = "t" * 40
EXPORT_SQL = {  # cùng câu SQL Ví dùng trong healthExport()
    "contracts": "SELECT * FROM insurance_contracts WHERE kind <> 'vehicle' ORDER BY id",
    "claims": "SELECT contract_id, claim_no, treatment_date, end_date, approved_date, facility, diagnosis, claimed, approved, "
              "status, note FROM insurance_claims WHERE contract_id IN (SELECT id FROM insurance_contracts WHERE kind <> "
              "'vehicle') ORDER BY contract_id, treatment_date DESC, id DESC",
    "benefits": "SELECT * FROM insurance_benefits ORDER BY contract_id, sort, id",
    "claim_lines": "SELECT l.benefit_id, l.amount, l.days, c.contract_id, c.treatment_date FROM insurance_claim_lines l "
                   "JOIN insurance_claims c ON c.id = l.claim_id WHERE c.status IN ('approved', 'partial')",
    "values": "SELECT contract_id, as_of, value FROM insurance_values v WHERE as_of = "
              "(SELECT MAX(as_of) FROM insurance_values w WHERE w.contract_id = v.contract_id)",
    "social_people": "SELECT profile_id, birth, sex FROM social_people",
    "social_salaries": "SELECT profile_id, from_month, salary FROM social_salaries",
}


def export_of(path, social_config=None) -> dict:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    out = {}
    for key, sql in EXPORT_SQL.items():
        try:
            out[key] = [dict(r) for r in conn.execute(sql)]
        except sqlite3.Error:      # file giả không đủ mọi bảng/cột; Ví thật luôn có
            out[key] = []
    out["claim_nos"] = [r[0] for r in conn.execute("SELECT claim_no FROM insurance_claims WHERE claim_no <> ''")]
    conn.close()
    out["social_config"] = social_config
    return out


class FakeWalletMcp:
    def __init__(self, export=lambda: {}):
        self.export, self.status, self.requests = export, 200, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"auth": self.headers.get("Authorization"), "body": body,
                                      "version": self.headers.get("MCP-Protocol-Version")})
                if fake.status != 200:
                    self.send_response(fake.status)
                    self.end_headers()
                    return
                name = body["params"]["name"]
                text = f'<ket_qua_cong_cu ten="{name}">\n{json.dumps(fake.export(), ensure_ascii=False)}\n</ket_qua_cong_cu>'
                raw = json.dumps({"jsonrpc": "2.0", "id": body["id"],
                                  "result": {"content": [{"type": "text", "text": text}], "isError": False}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def serve(monkeypatch, request, export) -> FakeWalletMcp:
    """Bật MCP giả, trỏ app vào nó, tắt bộ nhớ đệm và bản dự phòng (test đọc lại ngay sau khi sửa dữ liệu)."""
    fake = FakeWalletMcp(export)
    monkeypatch.setenv("FINWEALTH_MCP_URL", fake.url)
    monkeypatch.setenv("FINWEALTH_MCP_TOKEN", TOKEN)
    monkeypatch.setattr(finwealth, "CACHE_TTL", 0)
    monkeypatch.setattr(finwealth, "ERROR_TTL", 0)
    monkeypatch.setattr(finwealth, "STALE_MAX", 0)        # test nào thử bản cũ thì tự đặt lại
    finwealth.clear_cache()
    request.addfinalizer(fake.server.shutdown)
    return fake
