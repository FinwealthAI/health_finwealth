"""Chi phí từng lần khám: đọc kết quả bồi thường bảo hiểm tư nhân thẳng từ file SQLite của Finwealth (chỉ đọc) và ghép
với lần khám, hoá đơn (BHYT, người bệnh trả), sổ bồi thường của app → tổng chi phí, BHYT, tư nhân, tự trả."""
import asyncio
import sqlite3
from datetime import date

import pytest

from health_finwealth import finwealth
from health_finwealth.web import costs

# Đúng tên các cột Finwealth đang có (WalletUIClone/db.js) — Finwealth đổi cột nào app đang đọc thì test này phải đổi theo.
SCHEMA = """
CREATE TABLE insurance_contracts (id INTEGER PRIMARY KEY, profile_id TEXT, kind TEXT, name TEXT, insurer TEXT, policy_no TEXT,
  policyholder TEXT, insured TEXT, insured_birth TEXT, start_date TEXT, end_date TEXT, status TEXT, premium_amount REAL);
CREATE TABLE insurance_claims (id INTEGER PRIMARY KEY, contract_id INTEGER, claim_no TEXT, treatment_date TEXT, end_date TEXT,
  approved_date TEXT, facility TEXT, diagnosis TEXT, claimed REAL, approved REAL, status TEXT, note TEXT, source TEXT,
  created_at TEXT, updated_at TEXT);
"""
CONTRACTS = [  # id, kind, name, insurer, insured, insured_birth, start, end, status
    (6, "health", "PJICO sức khoẻ ba", "PJICO", "Trần Tấn Bình", "1960-02-10", "2025-11-01", "2027-10-31", "active"),
    (9, "health", "PTI người lạ", "PTI", "Nguyễn Văn Lạ", "1986-03-01", None, None, "active"),
    (2, "life", "Nhân thọ", "Manulife", "Trần Tấn Bình", "1960-02-10", None, None, "active"),
]
CLAIMS = [  # id, contract_id, claim_no, treatment_date, end_date, facility, claimed, approved, status, note
    (1, 6, "HS-1", "2026-03-10", None, "Bệnh viện Hồng Ngọc", 1500000, 1200000, "partial", "đồng chi trả 20%"),
    (2, 6, None, "2026-07-01", "2026-07-04", "Bệnh viện Đa khoa Hồng Ngọc - Phúc Trường Minh", 10000000, 0, "pending", None),
    (3, 6, None, "2026-08-20", None, "Vinmec Times City", 600000, 500000, "partial", None),
    (4, 6, None, "2025-12-20", None, "Vinmec", 300000, 300000, "approved", None),
    (5, 2, None, "2026-08-01", None, "Nhân thọ — không phải sức khoẻ", 1, 1, "approved", None),
]


def make_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO insurance_contracts (id, kind, name, insurer, insured, insured_birth, start_date, end_date, "
                     "status) VALUES (?,?,?,?,?,?,?,?,?)", CONTRACTS)
    conn.executemany("INSERT INTO insurance_claims (id, contract_id, claim_no, treatment_date, end_date, facility, claimed, "
                     "approved, status, note) VALUES (?,?,?,?,?,?,?,?,?,?)", CLAIMS)
    conn.execute("PRAGMA journal_mode=WAL")                    # như file thật của Finwealth
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def fw_server(tmp_path, monkeypatch, request):
    """Ví giả: dữ liệu (đúng cột thật) trong file tạm, app chỉ nhận qua MCP giả (tests/fake_wallet.py)."""
    from tests.fake_wallet import export_of, serve
    path = make_db(tmp_path / "vi_gia.db")
    request.node.fake_wallet = serve(monkeypatch, request, lambda: export_of(path))
    return path


def test_reads_only_health_contracts_and_their_claims_via_mcp(fw_server, request):
    data = finwealth.read(today=date(2026, 11, 22))
    assert data["status"] == "ok" and data["via"] == "mcp" and [c["id"] for c in data["contracts"]] == [6, 9]   # bỏ nhân thọ
    assert {c["contract_id"] for c in data["claims"]} == {6}                             # hồ sơ nhân thọ bỏ qua
    first = next(c for c in data["claims"] if c["claim_no"] == "HS-1")
    assert (first["insured"], first["date"], first["claimed"], first["approved"], first["status_label"], first["insurer"]) == \
        ("Trần Tấn Bình", "2026-03-10", 1500000, 1200000, "Duyệt một phần", "PJICO")
    binh = data["contracts"][0]
    assert (binh["insured_birth"], binh["insured_age"], binh["start"], binh["end"]) == ("1960-02-10", 66, "2025-11-01", "2027-10-31")
    assert asyncio.run(finwealth.health_claims())["status"] == "ok"
    req = request.node.fake_wallet.requests[0]
    assert req["body"]["params"]["name"] == "get_health_insurance_data" and req["auth"].startswith("Bearer ")


def test_off_unreachable_or_changed_format_degrade_to_a_message(fw_server, monkeypatch, request):
    fake = request.node.fake_wallet
    monkeypatch.delenv("WALLET_MCP_TOKEN")                                           # chưa đặt token → tắt
    assert finwealth.read()["status"] == "off" and not finwealth.configured()
    monkeypatch.setenv("WALLET_MCP_TOKEN", "t" * 40)
    good = fake.export
    fake.export = lambda: {**good(), "contracts": [{"kind": "health", "name": "x"}]}       # Ví đổi định dạng (thiếu cột)
    out = finwealth.read()
    assert out["status"] == "error" and "thiếu cột" in out["error"] and out["claims"] == []
    fake.export = lambda: {k: v for k, v in good().items() if k != "benefits"}          # Ví thiếu hẳn một bảng
    assert "thiếu bảng" in finwealth.read()["error"]
    fake.status = 401                                                                    # token bị thu hồi / hết hạn
    out = finwealth.read()
    assert out["status"] == "error" and "mcp-admin.js service" in out["error"]


def test_same_name_contracts_match_by_birth_date_first():
    a = {"id": "a", "name": "Phan Văn Tí", "age": 30, "birth_date": "1996-01-01"}
    b = {"id": "b", "name": "Phan Văn Tí", "age": 30, "birth_date": "1996-02-02"}
    contracts = [{"id": 1, "insured": "Phan Văn Tí (em)", "insured_birth": "1996-02-02", "insured_age": 30}]
    assert finwealth.match_members(contracts, [a, b])[1]["id"] == "b"


BINH = {"id": "binh", "name": "Trần Tấn Bình", "age": 66}
ANH = {"id": "anh", "name": "Nguyễn Thị Hoa", "age": 62}
KEYS = {"binh": "nha|tran tan binh|1960", "anh": "nha|nguyen thi hoa|1964"}


def inv(key, day, facility, total, bhyt, paid):
    return {"member_key": KEYS[key], "visit_date": day, "facility": facility, "total_amount": total,
            "insurance_paid": bhyt, "patient_paid": paid}


def test_costs_per_visit_bhyt_private_and_self_paid(fw_server):
    fw = finwealth.read(today=date(2026, 11, 22))
    visits = {"binh": [{"date": "2026-03-10", "facility": "BV Hồng Ngọc"}, {"date": "2026-04-15", "facility": "BV Bạch Mai"},
                       {"date": "2026-05-02", "facility": "PK Medlatec"}, {"date": "2026-07-02", "facility": "BV Hồng Ngọc"}],
              "anh": [{"date": "2026-02-01", "facility": "Phòng khám Thu Cúc"}]}
    invoices = [inv("binh", "2026-03-10", "Bệnh viện Hồng Ngọc", 1500000, None, 1500000),
                inv("binh", "2026-04-15", "Bệnh viện Bạch Mai", 800000, 640000, 160000),
                inv("anh", "2026-02-01", "Phòng khám Thu Cúc", 900000, None, 900000)]
    local = [{"id": 7, "member_key": KEYS["binh"], "visit_date": "2026-03-10", "facility": "Bệnh viện Hồng Ngọc",
              "amount_claimed": 1500000, "amount_paid": None, "status": "chua_nop", "status_label": "Chưa nộp", "insurer": "PJICO"},
             {"id": 8, "member_key": KEYS["anh"], "visit_date": "2026-02-01", "facility": "Phòng khám Thu Cúc",
              "amount_claimed": 900000, "amount_paid": 720000, "status": "da_tra", "status_label": "Đã chi trả", "insurer": "PTI"}]
    t = costs.build([BINH, ANH], KEYS, visits, invoices, local, fw, "2026-01-01", "2026-12-31")
    rows = {(r["member"]["id"], r["date"]): r for r in t["rows"]}
    a = rows[("binh", "2026-03-10")]
    assert (a["total"], a["bhyt"], a["paid"], a["private"], a["self"], a["claim_status"], a["claim_source"]) == \
        (1500000, None, 1500000, 1200000, 300000, "Duyệt một phần", "Finwealth")             # Finwealth thắng sổ của app
    b = rows[("binh", "2026-04-15")]
    assert (b["total"], b["bhyt"], b["self"], b["claim_status"]) == (800000, 640000, 160000, "Chưa có hồ sơ bồi thường")
    stay = rows[("binh", "2026-07-02")]                                    # nằm viện 01–04/07 khớp lần khám 02/07
    assert (stay["pending"], stay["paid"], stay["self"], stay["claim_level"]) == (10000000, 10000000, 10000000, "pending")
    vinmec = rows[("binh", "2026-08-20")]                                  # có hồ sơ bồi thường, chưa nhập phiếu khám
    assert (vinmec["visit"], vinmec["paid"], vinmec["private"], vinmec["self"]) == (False, 600000, 500000, 100000)
    anh = rows[("anh", "2026-02-01")]
    assert (anh["private"], anh["self"], anh["claim_source"]) == (720000, 180000, "Sổ của app")
    assert [(r["member"]["id"], r["date"]) for r in t["bare"]] == [("binh", "2026-05-02")]
    assert ("binh", "2025-12-20") not in rows                              # năm khác
    assert t["totals"] == {"total": 3200000, "bhyt": 640000, "paid": 13160000, "private": 2420000, "pending": 10000000,
                           "self": 10740000, "with_cost": 5}
    assert [(p["member"]["id"], p["visits"], p["private"]) for p in t["people"]] == [("binh", 5, 1700000), ("anh", 1, 720000)]
    assert t["superseded"] == {7} and [c["insured"] for c in t["unmatched"]] == ["Nguyễn Văn Lạ"]
    only = costs.build([BINH, ANH], KEYS, visits, invoices, local, fw, "2026-01-01", "2026-12-31", who="anh")
    assert [r["member"]["id"] for r in only["rows"]] == ["anh"]


def test_same_place_merges_branches_and_tolerates_missing_names():
    assert costs.same_place("BV Hồng Ngọc", "Bệnh viện Đa khoa Hồng Ngọc - Phúc Trường Minh")
    assert costs.same_place("Vinmec Times City", "Bệnh viện Đa khoa Quốc tế Vinmec Times City (458 Minh Khai)")
    assert costs.same_place(None, "BV Bạch Mai") and not costs.same_place("BV Bạch Mai", "BV Hồng Ngọc")


def test_claims_page_shows_costs_from_finwealth(fw_server, tmp_path, monkeypatch):
    from tests.test_viewer_access import app, login
    from health_finwealth import ledger
    from health_finwealth.store import users
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin", full_name="Quản trị")
    page = login(app(), "nha", "matkhau-nha1").get("/boi-thuong?nam=2026")
    assert page.status_code == 200
    assert "Chi phí từng lần khám" in page.text and "lấy từ <b>Finwealth</b>" in page.text
    assert "Trần Tấn Bình" in page.text and "chưa khớp được với ai" in page.text      # kho trống: hợp đồng chưa khớp ai


def test_insured_names_with_notes_and_claim_dates_a_day_off_still_match():
    """Tình huống mẫu: Finwealth ghi 'Trần Tấn Bình (ba)', 'Lê Minh Khang (Bin)'; hồ sơ của Khang ghi khám
    01/11 ở Nhi Đồng 1 trong khi phiếu khám ghi 02/11 (cùng nơi) → vẫn là lần khám đó; lần 07/11 cùng nơi thì quá xa."""
    khang = {"id": "khang", "name": "Lê Minh Khang", "age": 1}
    binh2 = {"id": "binh2", "name": "Trần Tấn Bình", "age": 65}
    other = {"id": "khang2", "name": "Lê Minh Khang", "age": 30}                   # trùng tên → phân biệt theo tuổi
    contracts = [{"id": 8, "insured": "Lê Minh Khang (Bin)", "insured_age": 1, "start": "2026-10-01", "end": "2027-09-30"},
                 {"id": 6, "insured": "Trần Tấn Bình (ba)", "insured_age": 65}]
    assert finwealth.person_name("Nguyễn Thị Hoa (mẹ)") == "Nguyễn Thị Hoa"
    assert {k: m["id"] for k, m in finwealth.match_members(contracts, [khang, binh2, other]).items()} == {8: "khang", 6: "binh2"}
    fw = {"contracts": contracts, "claims": [
        {"contract_id": 8, "date": "2026-11-01", "end": "2026-11-01", "facility": "Bệnh viện Nhi Đồng 1", "claimed": 1100000,
         "approved": 1000000, "status": "partial", "status_label": "Duyệt một phần", "insurer": "PTICARE"},
        {"contract_id": 6, "date": "2026-11-03", "end": None, "facility": "Bệnh viện Đa khoa Hồng Hưng", "claimed": 832718,
         "approved": 465438, "status": "partial", "status_label": "Duyệt một phần", "insurer": "PJICO"}]}
    keys = {"khang": "k1", "binh2": "k2", "khang2": "k3"}
    visits = {"khang": [{"date": "2026-11-07", "facility": "Bệnh viện Nhi Đồng 1"},
                       {"date": "2026-11-03", "facility": "Phòng khám Đa khoa Tâm Anh Quận 7"},
                       {"date": "2026-11-02", "facility": "Bệnh viện Nhi Đồng 1"}],
              "binh2": [{"date": "2026-11-03", "facility": "Bệnh viện Đa khoa Hồng Hưng"}]}
    local = [{"id": 1, "member_key": "k1", "visit_date": "2026-11-02", "facility": "Bệnh viện Nhi Đồng 1", "amount_claimed": 1100000,
              "status": "chua_nop", "status_label": "Chưa nộp"},
             {"id": 2, "member_key": "k1", "visit_date": "2026-11-03", "facility": "Phòng khám Đa khoa Tâm Anh Quận 7",
              "amount_claimed": 500000, "status": "chua_nop", "status_label": "Chưa nộp"}]
    t = costs.build([khang, binh2, other], keys, visits, [], local, fw, "2026-01-01", "2026-12-31")
    got = {(r["member"]["id"], r["date"]): (r["private"], r["claim_status"]) for r in t["rows"] if r["fw"]}
    assert got == {("khang", "2026-11-02"): (1000000, "Duyệt một phần"), ("binh2", "2026-11-03"): (465438, "Duyệt một phần")}
    assert not any(r["date"] == "2026-11-01" for r in t["rows"])                       # không tách thành dòng riêng
    assert t["superseded"] == {1} and t["unmatched"] == [] and t["totals"]["private"] == 1465438


def test_period_filter_presets_custom_range_and_links():
    from datetime import date
    today = date(2026, 11, 22)
    assert {o["key"]: (o["start"], o["end"]) for o in costs.presets(today)} == {
        "thang": ("2026-11-01", "2026-11-22"), "3thang": ("2026-09-01", "2026-11-22"), "12thang": ("2025-12-01", "2026-11-22"),
        "nam": ("2026-01-01", "2026-12-31"), "namtruoc": ("2025-01-01", "2025-12-31"), "tatca": (None, None)}
    assert costs.period({}, today)["key"] == "nam"                                   # mặc định: năm nay
    p = costs.period({"tu": "2026-11-30", "den": "2026-06-01"}, today)              # gõ ngược → tự đảo
    assert (p["start"], p["end"], p["label"], p["query"]) == ("2026-06-01", "2026-11-30", "01/06/2026 – 30/11/2026",
                                                              {"tu": "2026-06-01", "den": "2026-11-30"})
    assert costs.period({"tu": "2026-10-01", "den": "sai"}, today)["label"] == "Từ 01/10/2026"
    assert costs.period({"nam": "2024"}, today)["query"] == {"nam": "2024"}
    assert costs.period({"ky": "hack"}, today)["key"] == "nam"
    fw = {"contracts": [{"id": 6, "insured": "Trần Tấn Bình (ba)"}], "claims": [
        {"contract_id": 6, "date": "2026-11-03", "facility": "BV A", "claimed": 100, "approved": 80, "status": "partial",
         "status_label": "Duyệt một phần", "insurer": "PJICO"},
        {"contract_id": 6, "date": "2026-05-03", "facility": "BV A", "claimed": 50, "approved": 50, "status": "approved",
         "status_label": "Đã duyệt", "insurer": "PJICO"}]}
    t = costs.build([BINH], {"binh": "k"}, {}, [], [], fw, "2026-10-01", "2026-11-30")
    assert [r["date"] for r in t["rows"]] == ["2026-11-03"] and t["totals"]["private"] == 80
    assert costs.build([BINH], {"binh": "k"}, {}, [], [], fw)["totals"]["private"] == 130     # tất cả


def test_claims_page_period_filter_keeps_person_and_period_in_links(fw_server, tmp_path, monkeypatch, request):
    from tests.test_viewer_access import app, login
    from health_finwealth import ledger
    from health_finwealth.store import users
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin", full_name="Quản trị")
    c = login(app(), "nha", "matkhau-nha1")
    page = c.get("/boi-thuong?tu=2026-06-01&den=2026-11-30").text
    assert "01/06/2026 – 30/11/2026" in page and 'value="2026-06-01"' in page and 'value="2026-11-30"' in page
    assert "lấy từ <b>Finwealth</b>" in page and "lam-moi" not in page
    request.node.fake_wallet.status = 503                                               # Ví đang khởi động lại
    finwealth.clear_cache()
    err = c.get("/boi-thuong?tu=2026-06-01&den=2026-11-30").text
    assert "Ví trả về HTTP 503" in err and 'href="?tu=2026-06-01&amp;den=2026-11-30">Thử lại' in err   # thử lại giữ kỳ
    assert 'class="chip on" href="?ky=tatca"' in c.get("/boi-thuong?ky=tatca").text
    assert c.get("/boi-thuong?tu=abc&den=").status_code == 200


def test_ten_bien_cu_van_dung_kem_canh_bao(monkeypatch, caplog):
    """FINWEALTH_* là tên cũ của WALLET_*: vẫn đọc được, ghi cảnh báo một lần; tên mới thắng khi đặt cả hai."""
    from health_finwealth import finwealth
    monkeypatch.setattr(finwealth, "_warned", set())
    monkeypatch.delenv("WALLET_MCP_URL", raising=False)
    monkeypatch.setenv("FINWEALTH_MCP_TOKEN", "c" * 40)
    monkeypatch.setenv("FINWEALTH_MCP_URL", "http://127.0.0.1:7/mcp")
    with caplog.at_level("WARNING"):
        assert finwealth.api_configured()
        assert finwealth.wenv("WALLET_MCP_URL") == "http://127.0.0.1:7/mcp"
        finwealth.wenv("WALLET_MCP_TOKEN")
    assert sum("FINWEALTH_MCP_TOKEN" in r.message for r in caplog.records) == 1
    monkeypatch.setenv("WALLET_MCP_TOKEN", "m" * 40)
    assert finwealth.wenv("WALLET_MCP_TOKEN") == "m" * 40
