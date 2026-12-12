"""MCP get_insurance_terms: bảng quyền lợi nhận từ Ví qua MCP (chỉ đọc), hạn mức còn lại và che PII."""
import json
import sqlite3
from datetime import date

import pytest

from health_finwealth import finwealth
from health_finwealth.config import Settings
from health_finwealth.server import build_server
from tests.test_mcp_privacy import _call, _tool_names, pii_family  # noqa: F401

# Đúng tên cột Finwealth (WalletUIClone/db.js)
SCHEMA = """
CREATE TABLE insurance_contracts (id INTEGER PRIMARY KEY, kind TEXT, name TEXT, insurer TEXT, policy_no TEXT, policyholder TEXT,
  insured TEXT, insured_birth TEXT, beneficiary TEXT, start_date TEXT, end_date TEXT, status TEXT, sum_assured REAL,
  benefits TEXT, notes TEXT, premium_amount REAL DEFAULT 0, premium_period TEXT DEFAULT 'year', mandatory_years REAL);
CREATE TABLE insurance_values (id INTEGER PRIMARY KEY, contract_id INTEGER, as_of TEXT, value REAL);
CREATE TABLE insurance_benefits (id INTEGER PRIMARY KEY, contract_id INTEGER, product TEXT, insured TEXT, insured_birth TEXT,
  category TEXT, name TEXT, amount REAL, basis TEXT, conditions TEXT, waiting_days INTEGER, end_date TEXT, max_count INTEGER,
  used_count INTEGER DEFAULT 0, child_adjust INTEGER DEFAULT 0, headline INTEGER DEFAULT 0, sort INTEGER DEFAULT 0, notes TEXT,
  limit_type TEXT, pool_id INTEGER);
CREATE TABLE insurance_claims (id INTEGER PRIMARY KEY, contract_id INTEGER, treatment_date TEXT, status TEXT, claim_no TEXT);
CREATE TABLE insurance_claim_lines (id INTEGER PRIMARY KEY, claim_id INTEGER, benefit_id INTEGER, amount REAL, days INTEGER);
"""


@pytest.fixture
def fw_db(tmp_path, monkeypatch, request):
    """Ví giả: dữ liệu trong file tạm, app chỉ nhận qua MCP giả (tests/fake_wallet.py), kèm tham số BHXH."""
    from tests.fake_wallet import export_of, serve
    path = tmp_path / "vi_gia.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO insurance_contracts VALUES (1,'health','Thẻ sức khoẻ','PJICO','POL-778899','Lê Thị Ngoài',"
                 "'Nguyễn Văn Hùng','1985-04-12','Lê Thị Ngoài','2026-01-01',NULL,'active',0,NULL,"
                 "'HĐ POL-778899, người thụ hưởng Lê Thị Ngoài',0,'year',NULL)")
    conn.execute("INSERT INTO insurance_contracts VALUES (2,'life','Nhân thọ','Manulife',NULL,NULL,'Trần Người Lạ',NULL,NULL,"
                 "NULL,NULL,'ended',1,NULL,NULL,0,'year',NULL)")
    conn.executemany("INSERT INTO insurance_values (contract_id, as_of, value) VALUES (?,?,?)",
                     [(2, "2025-06-30", 1_000_000), (2, "2026-06-30", 2_500_000)])
    cols = "(id, contract_id, category, name, amount, conditions, limit_type, pool_id, max_count, waiting_days)"
    conn.executemany(f"INSERT INTO insurance_benefits {cols} VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (1, 1, "medical", "Hạn mức chung nội trú", 10_000_000, None, "pool", None, None, None),
        (2, 1, "medical", "Nằm viện", 8_000_000, "Nguyễn Văn Hùng, hợp đồng POL-778899", "year", 1, None, None),
        (3, 1, "medical", "Phẫu thuật", 9_000_000, None, "year", 1, None, 30),
        (4, 2, "critical", "Bệnh hiểm nghèo", 5, None, None, None, None, None),
    ])
    conn.executemany("INSERT INTO insurance_claims (id, contract_id, treatment_date, status) VALUES (?,?,?,?)", [
        (1, 1, "2026-03-01", "approved"), (2, 1, "2026-04-01", "pending"), (3, 1, "2025-03-01", "approved")])
    conn.executemany("INSERT INTO insurance_claim_lines VALUES (?,?,?,?,?)", [
        (1, 1, 3, 4_000_000, None), (2, 2, 2, 1_000_000, None), (3, 3, 2, 1_000_000, None)])
    conn.commit()
    conn.close()
    serve(monkeypatch, request, lambda: export_of(path, CFG["socialInsurance"]))
    monkeypatch.delenv("WALLET_OWNER", raising=False)
    monkeypatch.delenv("MCP_OWNER", raising=False)
    return path


def _server(**kw):
    kw.setdefault("mcp_member_aliases", {"Nguyễn Văn Hùng": "Bố"})  # không có bí danh thì MCP giữ tên thật
    return build_server(Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha", **kw))


def test_policy_year_and_pool_remaining(fw_db):
    assert finwealth.policy_year("2024-02-29", None, "2025-03-01") == {"from": "2025-02-28", "to": "2026-02-27"}
    benefits = {b["benefit_id"]: b for b in finwealth.read_terms(date(2026, 1, 15))["contracts"][0]["benefits"]}
    # chỉ hồ sơ được duyệt trong năm hợp đồng này mới trừ; hạn mức chung ghìm hạn mức riêng
    assert benefits[1]["remaining"] == 6_000_000
    assert benefits[2]["remaining"] == 8_000_000 and benefits[2]["available"] == 6_000_000
    assert benefits[3]["status"] == "waiting" and benefits[3]["waiting_until"] == "2026-01-31"


def test_tool_filters_and_redacts(pii_family, fw_db):
    mcp = _server(mcp_privacy_mode="strict")
    out = _call(mcp, "get_insurance_terms", member="p1", query="nam vien")
    assert [c["contract_id"] for c in out["contracts"]] == [1]
    assert [b["name"] for b in out["contracts"][0]["benefits"]] == ["Nằm viện"]
    assert out["contracts"][0]["insured"] == "Bố"
    everything = json.dumps(_call(mcp, "get_insurance_terms", include_inactive=True), ensure_ascii=False)
    for leaked in ("POL-778899", "Lê Thị Ngoài", "Trần Người Lạ", "Nguyễn Văn Hùng", "1985-04-12"):
        assert leaked not in everything


def test_tool_hidden_with_insurance(pii_family, fw_db):
    assert "get_insurance_terms" not in _tool_names(_server(mcp_privacy_mode="strict", mcp_privacy_hide_insurance=True))


def test_kind_filter_life_vs_health(pii_family, fw_db):
    conn = sqlite3.connect(fw_db)
    conn.execute("UPDATE insurance_contracts SET status='active', insured='Nguyễn Văn Hùng', premium_amount=12000000, "
                 "premium_period='year' WHERE id=2")
    conn.execute("INSERT INTO insurance_benefits (id, contract_id, category, name, amount) VALUES (5, 2, 'death', 'Tử vong', 1e9)")
    conn.commit()
    conn.close()
    mcp = _server(mcp_privacy_mode="strict")
    health = _call(mcp, "get_insurance_terms")
    # hợp đồng nhân thọ chỉ góp quyền lợi bệnh hiểm nghèo (bổ trợ) khi hỏi sức khoẻ
    assert [b["name"] for b in health["contracts"][1]["benefits"]] == ["Bệnh hiểm nghèo"]
    life = _call(mcp, "get_insurance_terms", kind="nhan_tho")
    assert [c["contract_id"] for c in life["contracts"]] == [2]
    assert {b["name"] for b in life["contracts"][0]["benefits"]} == {"Bệnh hiểm nghèo", "Tử vong"}
    assert life["contracts"][0]["account_value"] == {"as_of": "2026-06-30", "value": 2_500_000}
    assert life["contracts"][0]["premium"]["amount"] == 12_000_000 and life["contracts"][0]["insured"] == "Bố"


CFG = {"socialInsurance": {
    "checkedAt": "2026-11-05", "retirementAge": {"male": 62, "female": 60}, "minYears": 15, "pensionStartsNextMonth": True,
    "maxRate": 0.75, "pensionRate": {"male": {"points": [[15, 0.4], [20, 0.45]], "perYearAfter": 0.02},
                                     "female": {"points": [[15, 0.45]], "perYearAfter": 0.02}},
    "rates": {"employee": [{"key": "pension", "label": "BHXH", "rate": 0.08}, {"key": "health", "label": "BHYT", "rate": 0.015}],
              "employer": [{"key": "social", "label": "BHXH", "rate": 0.175}]},
    "luongCoSo": [["2024-07", 2340000]], "capTimes": 20, "adjustFactors": {"2010": 1.5, "2025": 1.0}}}


def test_social_insurance_matches_by_birth_and_hides_birth(pii_family, fw_db):
    conn = sqlite3.connect(fw_db)
    conn.executescript("CREATE TABLE social_people (profile_id TEXT, birth TEXT, sex TEXT);"
                       "CREATE TABLE social_salaries (profile_id TEXT, from_month TEXT, salary REAL);")
    conn.executemany("INSERT INTO social_people VALUES (?,?,?)", [("a", "1985-04-12", "male"), ("x", "1970-01-01", "female")])
    conn.executemany("INSERT INTO social_salaries VALUES (?,?,?)", [("a", "2010-01", 10_000_000), ("a", "2025-01", 60_000_000)])
    conn.commit()
    conn.close()

    res = finwealth.read_social(date(2026, 12, 1))["people"][0]["result"]
    assert res["paid"]["years"] == 16 and res["conditions"]["age"]["retire_day"] == "2047-04-12"
    assert res["contribution_now"]["base"] == 46_800_000                        # trần 20 × lương cơ sở
    assert res["pension_estimate"]["start"] == "2047-05-01" and res["pension_estimate"]["rate"] == 0.75

    out = _call(_server(mcp_privacy_mode="strict"), "get_social_insurance")
    text = json.dumps(out, ensure_ascii=False)
    assert [p["member"] for p in out["people"]] == ["Bố"] and out["not_in_health_records"] == 1
    assert out["people"][0]["conditions"]["age"]["retire_year"] == "2047"
    for leaked in ("1985-04-12", "2047-04-12", "2047-05", "1970-01-01", "Nguyễn Văn Hùng"):
        assert leaked not in text


def test_strict_hides_contract_notes_and_claim_numbers_and_shortens_long_lists(pii_family, fw_db):
    conn = sqlite3.connect(fw_db)
    conn.execute("UPDATE insurance_contracts SET notes = 'đại lý Phạm Thị Đại Lý (mã 60001111)' WHERE id = 1")
    conn.execute("UPDATE insurance_claims SET claim_no = '9911223' WHERE id = 1")
    conn.execute("UPDATE insurance_benefits SET conditions = 'Hồ sơ 9911223 trừ 20%; số thẻ 445566/4' WHERE id = 2")
    conn.commit()
    mcp = _server(mcp_privacy_mode="strict")
    out = _call(mcp, "get_insurance_terms")
    text = json.dumps(out, ensure_ascii=False)
    assert out["contracts"][0]["notes_hidden"] is True and "shortened" not in out
    for leaked in ("Phạm Thị Đại Lý", "60001111", "9911223", "445566"):
        assert leaked not in text
    assert "trừ 20%" in text

    conn.execute("UPDATE insurance_benefits SET end_date = '2060-04-12' WHERE id = 2")   # sinh nhật 75 tuổi
    conn.commit()
    ends = _call(mcp, "get_insurance_terms", query="nam vien")
    assert ends["contracts"][0]["benefits"][0]["benefit_end"] == "2060" and "04-12" not in json.dumps(ends)

    conn.executemany("INSERT INTO insurance_benefits (contract_id, category, name, amount) VALUES (1, 'medical', ?, 1000)",
                     [(f"Quyền lợi {i}",) for i in range(50)])
    conn.commit()
    conn.close()
    long = _call(mcp, "get_insurance_terms")
    assert "shortened" in long and all(isinstance(b, str) for b in long["contracts"][0]["benefits"])
    assert isinstance(_call(mcp, "get_insurance_terms", query="nam vien")["contracts"][0]["benefits"][0], dict)
