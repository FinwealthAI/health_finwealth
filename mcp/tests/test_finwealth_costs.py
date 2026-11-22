"""Chi phí từng lần khám: đọc kết quả bồi thường bảo hiểm tư nhân từ Finwealth (MCP, chỉ đọc) và ghép với lần khám,
hoá đơn (BHYT, người bệnh trả), sổ bồi thường của app → tổng chi phí, BHYT, tư nhân, tự trả."""
import asyncio
import json

import httpx
import pytest

from health_finwealth import finwealth
from health_finwealth.web import costs

CONTRACTS = [
    {"id": 6, "name": "PJICO sức khoẻ ba", "kind": "health", "insurer": "PJICO", "insured": "Phan Tấn Vinh",
     "insuredAge": 66, "startDate": "2025-12-01", "endDate": "2027-11-30", "status": "active"},
    {"id": 9, "name": "PTI người lạ", "kind": "health", "insurer": "PTI", "insured": "Nguyễn Văn Lạ", "insuredAge": 40},
    {"id": 2, "name": "Nhân thọ", "kind": "life", "insurer": "Manulife", "insured": "Phan Tấn Vinh"},
]
CLAIMS = {6: [
    {"id": 1, "claimNo": "HS-1", "treatmentDate": "2026-03-10", "facility": "Bệnh viện Hồng Ngọc", "claimed": 1500000,
     "approved": 1200000, "status": "partial", "note": "đồng chi trả 20%"},
    {"id": 2, "treatmentDate": "2026-07-01", "endDate": "2026-07-04",
     "facility": "Bệnh viện Đa khoa Hồng Ngọc - Phúc Trường Minh", "claimed": 10000000, "approved": 0, "status": "pending"},
    {"id": 3, "treatmentDate": "2026-08-20", "facility": "Vinmec Times City", "claimed": 600000, "approved": 500000,
     "status": "partial"},
    {"id": 4, "treatmentDate": "2025-12-20", "facility": "Vinmec", "claimed": 300000, "approved": 300000, "status": "approved"}],
    9: []}


def mcp_server(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer fwmcp_test"
        assert request.headers["mcp-protocol-version"] == finwealth.PROTOCOL
        msg = json.loads(request.content)
        assert msg["method"] == "tools/call"
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        calls.append((name, args))
        data = {"asOf": "2026-11-22", "contracts": CONTRACTS} if name == "get_insurance" else \
            {**next(c for c in CONTRACTS if c["id"] == args["contract_id"]), "claims": CLAIMS[args["contract_id"]]}
        text = f'<ket_qua_cong_cu ten="{name}">\n{json.dumps(data, ensure_ascii=False).replace("<", chr(92) + "u003c")}\n</ket_qua_cong_cu>'
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"],
                                         "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    return handler


@pytest.fixture
def fw_server(monkeypatch):
    calls = []
    monkeypatch.setenv("FINWEALTH_MCP_TOKEN", "fwmcp_test")
    monkeypatch.setattr(finwealth, "_transport", httpx.MockTransport(mcp_server(calls)))
    finwealth.clear_cache()
    yield calls
    finwealth.clear_cache()


def test_reads_only_health_contracts_and_their_claims(fw_server):
    data = asyncio.run(finwealth.fetch())
    assert data["status"] == "ok" and [c["id"] for c in data["contracts"]] == [6, 9]      # hợp đồng nhân thọ bỏ qua
    assert sorted(a.get("contract_id", 0) for _, a in fw_server) == [0, 6, 9]           # chỉ đọc chi tiết hợp đồng sức khoẻ
    first = data["claims"][0]
    assert (first["insured"], first["date"], first["claimed"], first["approved"], first["status_label"], first["insurer"]) == \
        ("Phan Tấn Vinh", "2026-03-10", 1500000, 1200000, "Duyệt một phần", "PJICO")
    asyncio.run(finwealth.health_claims())
    asyncio.run(finwealth.health_claims())                                             # lần hai lấy từ bộ nhớ
    assert len(fw_server) == 6 and finwealth.peek()["status"] == "ok"


def test_not_configured_or_bad_token_degrades_to_a_message(monkeypatch):
    monkeypatch.delenv("FINWEALTH_MCP_TOKEN", raising=False)
    assert asyncio.run(finwealth.fetch())["status"] == "off"
    monkeypatch.setenv("FINWEALTH_MCP_TOKEN", "fwmcp_het_han")
    monkeypatch.setattr(finwealth, "_transport", httpx.MockTransport(lambda r: httpx.Response(401, json={})))
    out = asyncio.run(finwealth.fetch())
    assert out["status"] == "error" and "hết hạn" in out["error"] and out["claims"] == []

    def boom(request):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(finwealth, "_transport", httpx.MockTransport(boom))
    assert "Không kết nối được Finwealth" in asyncio.run(finwealth.fetch())["error"]


VINH = {"id": "vinh", "name": "Phan Tấn Vinh", "age": 66}
ANH = {"id": "anh", "name": "Lê Thị Lệ Ảnh", "age": 62}
KEYS = {"vinh": "nha|phan tan vinh|1960", "anh": "nha|le thi le anh|1964"}


def inv(key, day, facility, total, bhyt, paid):
    return {"member_key": KEYS[key], "visit_date": day, "facility": facility, "total_amount": total,
            "insurance_paid": bhyt, "patient_paid": paid}


def test_costs_per_visit_bhyt_private_and_self_paid(fw_server):
    fw = asyncio.run(finwealth.fetch())
    visits = {"vinh": [{"date": "2026-03-10", "facility": "BV Hồng Ngọc"}, {"date": "2026-04-15", "facility": "BV Bạch Mai"},
                       {"date": "2026-05-02", "facility": "PK Medlatec"}, {"date": "2026-07-02", "facility": "BV Hồng Ngọc"}],
              "anh": [{"date": "2026-02-01", "facility": "Phòng khám Thu Cúc"}]}
    invoices = [inv("vinh", "2026-03-10", "Bệnh viện Hồng Ngọc", 1500000, None, 1500000),
                inv("vinh", "2026-04-15", "Bệnh viện Bạch Mai", 800000, 640000, 160000),
                inv("anh", "2026-02-01", "Phòng khám Thu Cúc", 900000, None, 900000)]
    local = [{"id": 7, "member_key": KEYS["vinh"], "visit_date": "2026-03-10", "facility": "Bệnh viện Hồng Ngọc",
              "amount_claimed": 1500000, "amount_paid": None, "status": "chua_nop", "status_label": "Chưa nộp", "insurer": "PJICO"},
             {"id": 8, "member_key": KEYS["anh"], "visit_date": "2026-02-01", "facility": "Phòng khám Thu Cúc",
              "amount_claimed": 900000, "amount_paid": 720000, "status": "da_tra", "status_label": "Đã chi trả", "insurer": "PTI"}]
    t = costs.build([VINH, ANH], KEYS, visits, invoices, local, fw, "2026-01-01", "2026-12-31")
    rows = {(r["member"]["id"], r["date"]): r for r in t["rows"]}
    a = rows[("vinh", "2026-03-10")]
    assert (a["total"], a["bhyt"], a["paid"], a["private"], a["self"], a["claim_status"], a["claim_source"]) == \
        (1500000, None, 1500000, 1200000, 300000, "Duyệt một phần", "Finwealth")             # Finwealth thắng sổ của app
    b = rows[("vinh", "2026-04-15")]
    assert (b["total"], b["bhyt"], b["self"], b["claim_status"]) == (800000, 640000, 160000, "Chưa có hồ sơ bồi thường")
    stay = rows[("vinh", "2026-07-02")]                                    # nằm viện 01–04/07 khớp lần khám 02/07
    assert (stay["pending"], stay["paid"], stay["self"], stay["claim_level"]) == (10000000, 10000000, 10000000, "pending")
    vinmec = rows[("vinh", "2026-08-20")]                                  # có hồ sơ bồi thường, chưa nhập phiếu khám
    assert (vinmec["visit"], vinmec["paid"], vinmec["private"], vinmec["self"]) == (False, 600000, 500000, 100000)
    anh = rows[("anh", "2026-02-01")]
    assert (anh["private"], anh["self"], anh["claim_source"]) == (720000, 180000, "Sổ của app")
    assert [(r["member"]["id"], r["date"]) for r in t["bare"]] == [("vinh", "2026-05-02")]
    assert ("vinh", "2025-12-20") not in rows                              # năm khác
    assert t["totals"] == {"total": 3200000, "bhyt": 640000, "paid": 13160000, "private": 2420000, "pending": 10000000,
                           "self": 10740000, "with_cost": 5}
    assert [(p["member"]["id"], p["visits"], p["private"]) for p in t["people"]] == [("vinh", 5, 1700000), ("anh", 1, 720000)]
    assert t["superseded"] == {7} and [c["insured"] for c in t["unmatched"]] == ["Nguyễn Văn Lạ"]
    only = costs.build([VINH, ANH], KEYS, visits, invoices, local, fw, "2026-01-01", "2026-12-31", who="anh")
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
    assert "Phan Tấn Vinh" in page.text and "chưa khớp được với ai" in page.text      # kho trống: hợp đồng chưa khớp ai


def test_insured_names_with_notes_and_claim_dates_a_day_off_still_match():
    """Dữ liệu thật 22/11/2026: Finwealth ghi 'Phan Tấn Vinh (ba)', 'Phan Hà Thiện Khôi (Sonic)'; hồ sơ của Khôi ghi khám
    01/11 ở Nhi Đồng 1 trong khi phiếu khám ghi 02/11 (cùng nơi) → vẫn là lần khám đó; lần 07/11 cùng nơi thì quá xa."""
    khoi = {"id": "khoi", "name": "Phan Hà Thiện Khôi", "age": 1}
    vinh2 = {"id": "vinh2", "name": "Phan Tấn Vinh", "age": 65}
    other = {"id": "khoi2", "name": "Phan Hà Thiện Khôi", "age": 30}                   # trùng tên → phân biệt theo tuổi
    contracts = [{"id": 8, "insured": "Phan Hà Thiện Khôi (Sonic)", "insured_age": 1, "start": "2026-10-01", "end": "2027-09-30"},
                 {"id": 6, "insured": "Phan Tấn Vinh (ba)", "insured_age": 65}]
    assert finwealth.person_name("Lê Thị Lệ Ảnh (mẹ)") == "Lê Thị Lệ Ảnh"
    assert {k: m["id"] for k, m in finwealth.match_members(contracts, [khoi, vinh2, other]).items()} == {8: "khoi", 6: "vinh2"}
    fw = {"contracts": contracts, "claims": [
        {"contract_id": 8, "date": "2026-11-01", "end": "2026-11-01", "facility": "Bệnh viện Nhi Đồng 1", "claimed": 1100000,
         "approved": 1000000, "status": "partial", "status_label": "Duyệt một phần", "insurer": "PTICARE"},
        {"contract_id": 6, "date": "2026-11-03", "end": None, "facility": "Bệnh viện Đa khoa Hồng Hưng", "claimed": 832718,
         "approved": 465438, "status": "partial", "status_label": "Duyệt một phần", "insurer": "PJICO"}]}
    keys = {"khoi": "k1", "vinh2": "k2", "khoi2": "k3"}
    visits = {"khoi": [{"date": "2026-11-07", "facility": "Bệnh viện Nhi Đồng 1"},
                       {"date": "2026-11-03", "facility": "Phòng khám Đa khoa Tâm Anh Quận 7"},
                       {"date": "2026-11-02", "facility": "Bệnh viện Nhi Đồng 1"}],
              "vinh2": [{"date": "2026-11-03", "facility": "Bệnh viện Đa khoa Hồng Hưng"}]}
    local = [{"id": 1, "member_key": "k1", "visit_date": "2026-11-02", "facility": "Bệnh viện Nhi Đồng 1", "amount_claimed": 1100000,
              "status": "chua_nop", "status_label": "Chưa nộp"},
             {"id": 2, "member_key": "k1", "visit_date": "2026-11-03", "facility": "Phòng khám Đa khoa Tâm Anh Quận 7",
              "amount_claimed": 500000, "status": "chua_nop", "status_label": "Chưa nộp"}]
    t = costs.build([khoi, vinh2, other], keys, visits, [], local, fw, "2026-01-01", "2026-12-31")
    got = {(r["member"]["id"], r["date"]): (r["private"], r["claim_status"]) for r in t["rows"] if r["fw"]}
    assert got == {("khoi", "2026-11-02"): (1000000, "Duyệt một phần"), ("vinh2", "2026-11-03"): (465438, "Duyệt một phần")}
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
    fw = {"contracts": [{"id": 6, "insured": "Phan Tấn Vinh (ba)"}], "claims": [
        {"contract_id": 6, "date": "2026-11-03", "facility": "BV A", "claimed": 100, "approved": 80, "status": "partial",
         "status_label": "Duyệt một phần", "insurer": "PJICO"},
        {"contract_id": 6, "date": "2026-05-03", "facility": "BV A", "claimed": 50, "approved": 50, "status": "approved",
         "status_label": "Đã duyệt", "insurer": "PJICO"}]}
    t = costs.build([VINH], {"vinh": "k"}, {}, [], [], fw, "2026-10-01", "2026-11-30")
    assert [r["date"] for r in t["rows"]] == ["2026-11-03"] and t["totals"]["private"] == 80
    assert costs.build([VINH], {"vinh": "k"}, {}, [], [], fw)["totals"]["private"] == 130     # tất cả


def test_claims_page_period_filter_keeps_person_and_period_in_links(fw_server, tmp_path, monkeypatch):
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
    assert "tu=2026-06-01&amp;den=2026-11-30&amp;lam-moi=1" in page                    # cập nhật lại giữ nguyên kỳ
    assert 'class="chip on" href="?ky=tatca"' in c.get("/boi-thuong?ky=tatca").text
    assert c.get("/boi-thuong?tu=abc&den=").status_code == 200
