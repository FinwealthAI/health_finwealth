import pytest

from health_finwealth import fmt, ledger

OWNER = "nha_binh"
BINH = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "owner": OWNER}
KEY = ledger.member_key(BINH["name"], BINH["birth_date"], OWNER)


@pytest.fixture
def conn(tmp_path):
    with ledger.connect(tmp_path / "t.db") as c:
        yield c


def _cov(conn, insurer, start, end, limit=20_000_000, days=30):
    return ledger.upsert_coverage(conn, owner=OWNER, member_name=BINH["name"], birth_date=BINH["birth_date"], kind="tu_nhan",
                                  insurer=insurer, annual_limit=limit, claim_deadline_days=days,
                                  valid_from=start, valid_to=end)


def _invoice(conn, draft, day, paid, facility="BV A", kind="hoa_don", **flags):
    return ledger.record_document(conn, draft_id=draft, member=BINH, doc_date=day, kind=kind, facility=facility,
                                  encounter_id=None, files=[], billing={"invoice_date": day, "patient_paid": paid},
                                  **flags)


def test_money_parsing_vietnamese_format():
    assert ledger.parse_money("1.250.000 đ") == 1_250_000
    assert ledger.parse_money("350,000") == 350_000
    assert ledger.parse_money(None) is None
    assert fmt.vnd(1250000) == "1.250.000 đ"


def test_insurer_changes_each_year_claim_follows_visit_date(conn):
    a = _cov(conn, "Công ty A", "2025-01-01", "2025-12-31")
    b = _cov(conn, "Công ty B", "2026-01-01", "2026-12-31")
    old = _invoice(conn, "d1", "2025-06-10", "500.000")
    new = _invoice(conn, "d2", "2026-11-12", "800.000")
    assert ledger.get_claim(conn, old["claim_id"])["coverage_id"] == a
    assert ledger.get_claim(conn, new["claim_id"])["insurer"] == "Công ty B"
    assert ledger.get_claim(conn, new["claim_id"])["coverage_id"] == b


def test_renewal_with_same_insurer_keeps_old_period(conn):
    y1 = _cov(conn, "Công ty A", "2025-01-01", "2025-12-31", limit=10_000_000)
    y2 = _cov(conn, "Công ty A", "2026-01-01", "2026-12-31", limit=30_000_000)
    assert y1 != y2 and len(ledger.coverages(conn, KEY)) == 2
    # sửa thông tin CÙNG kỳ thì cập nhật, không tạo dòng mới
    assert _cov(conn, "công ty a", "2026-01-01", "2026-12-31", limit=35_000_000) == y2
    assert len(ledger.coverages(conn, KEY)) == 2


def test_no_private_coverage_on_visit_date_means_no_claim(conn):
    _cov(conn, "Công ty A", "2026-01-01", "2026-12-31")
    out = _invoice(conn, "d1", "2025-12-20", "400.000")
    assert out["invoice_id"] and out["claim_id"] is None


def test_deadline_and_several_invoices_same_visit_accumulate(conn):
    _cov(conn, "Công ty B", "2026-01-01", "2026-12-31", days=60)
    first = _invoice(conn, "d1", "2026-11-12", "300.000")
    second = _invoice(conn, "d2", "2026-11-12", "200.000")     # hoá đơn thuốc cùng lần khám
    assert first["claim_id"] == second["claim_id"]
    c = ledger.get_claim(conn, first["claim_id"])
    assert c["amount_claimed"] == 500_000 and c["deadline"] == "2027-01-11" and c["status"] == "chua_nop"


def test_checklist_reflects_documents_of_the_visit(conn):
    _cov(conn, "Công ty B", "2026-01-01", "2026-12-31")
    cid = _invoice(conn, "d1", "2026-11-12", "300.000")["claim_id"]
    have = {x["code"]: x["have"] for x in ledger.get_claim(conn, cid)["checklist"]}
    assert have == {"hoa_don": True, "kham": False}
    ledger.record_document(conn, draft_id="d2", member=BINH, doc_date="2026-11-12", kind="phieu_kham", facility="BV A",
                           encounter_id="e1", files=[], billing=None, has_meds=True)
    have = {x["code"]: x["have"] for x in ledger.get_claim(conn, cid)["checklist"]}
    assert have == {"hoa_don": True, "kham": True, "don_thuoc": True}


def test_claim_workflow_and_limit_per_contract_period(conn):
    _cov(conn, "Công ty A", "2025-01-01", "2025-12-31", limit=10_000_000)
    _cov(conn, "Công ty B", "2026-01-01", "2026-12-31", limit=20_000_000)
    cid = _invoice(conn, "d1", "2026-11-12", "1.000.000")["claim_id"]
    with pytest.raises(ValueError, match="số tiền"):
        ledger.update_claim(conn, cid, status="da_tra")
    ledger.update_claim(conn, cid, status="da_nop", claim_number="HS-123", on="2026-11-15")
    c = ledger.update_claim(conn, cid, status="da_tra", amount_paid=800_000, on="2026-11-30")
    assert c["submitted_at"] == "2026-11-15" and c["resolved_at"] == "2026-11-30"
    assert [h["status"] for h in c["history"]] == ["chua_nop", "da_nop", "da_tra"]
    [lim] = ledger.private_limit_left(conn, KEY, on="2026-12-01")      # chỉ hợp đồng đang hiệu lực
    assert lim["insurer"] == "Công ty B" and lim["left"] == 19_200_000
    s = ledger.money_summary(conn, 2026, owner=OWNER)
    assert s["family_paid"] == 1_000_000 and s["private_reimbursed"] == 800_000 and s["out_of_pocket"] == 200_000


def test_accounts_never_see_each_others_ledger(conn):
    _cov(conn, "Công ty B", "2026-01-01", "2026-12-31")
    _invoice(conn, "d1", "2026-11-12", "750.000")
    other = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "owner": "nha_khac"}   # trùng tên, KHÁC tài khoản
    ledger.upsert_coverage(conn, owner="nha_khac", member_name=other["name"], birth_date=other["birth_date"],
                           kind="tu_nhan", insurer="Công ty C", valid_from="2026-01-01", valid_to="2026-12-31")
    assert len(ledger.claims(conn, owner=OWNER)) == 1
    assert ledger.claims(conn, owner="nha_khac") == []
    assert [c["insurer"] for c in ledger.coverages(conn, owner="nha_khac")] == ["Công ty C"]
    assert ledger.money_summary(conn, 2026, owner="nha_khac")["family_paid"] == 0
    cid = ledger.claims(conn, owner=OWNER)[0]["id"]
    with pytest.raises(ValueError):
        ledger.update_claim(conn, cid, owner="nha_khac", status="tu_choi")
    with pytest.raises(ValueError):
        ledger.get_claim(conn, cid, owner="nha_khac")
    with pytest.raises(ValueError):
        ledger.coverages(conn)            # thiếu cả key lẫn owner → không trả "tất cả"
