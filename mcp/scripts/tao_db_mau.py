"""Tạo bộ DỮ LIỆU MẪU (toàn bộ là dữ liệu BỊA) để chạy thử / kiểm thử app mà không đụng dữ liệu thật.

Cách dùng (từ thư mục mcp/):
    python3 scripts/tao_db_mau.py                 # ghi vào một thư mục tạm mới (mktemp), in đường dẫn + biến môi trường
    python3 scripts/tao_db_mau.py --out /tmp/hf-mau   # thư mục do mình chọn (phải rỗng hoặc chưa có)

Kết quả trong thư mục đích:
    family.db           DB của app (SQLite THƯỜNG, không mã hoá — giống test: HF_DB_KEY trống, máy thử không cần SQLCipher)
    drafts/             thư mục bản nháp nhập phiếu (IMPORT_DRAFT_DIR) — các phiếu mẫu đã ghi nằm ở drafts/committed/
    vi-mau.json         dữ liệu bảo hiểm / BHXH giả đúng định dạng get_health_insurance_data của Ví (kèm tham số BHXH giả)
    env.sh              các biến môi trường để chạy web / MCP trên bộ mẫu (`set -a; . <thư mục>/env.sh; set +a`)

App chỉ lấy dữ liệu Ví qua MCP, không mở file của Ví. Muốn trang Bồi thường / get_insurance_terms / get_social_insurance
có số khi chạy thử, bật MCP Ví giả ở terminal khác: `python3 scripts/vi_mcp_mau.py <thư mục>/vi-mau.json` (env.sh đã trỏ
FINWEALTH_MCP_URL / FINWEALTH_MCP_TOKEN vào nó).

Một hộ (tài khoản quản trị `nha_mau`, tài khoản chỉ xem `xem_mau` thấy mẹ và con), bốn người bịa: bố, mẹ, con nhỏ, bà.
Phiếu khám / xét nghiệm có chỉ số (2 lần đo để có xu hướng), đơn thuốc + lịch nhắc uống, tiêm chủng (có hẹn mũi sau),
hẹn tái khám, thẻ BHYT bịa, bảo hiểm tư nhân → hồ sơ bồi thường tự mở từ hoá đơn, dinh dưỡng của con.

Dữ liệu đi qua CHÍNH hàm của app (importer.create_draft/commit, ledger, users, reminders, nutrition) trên DB tạm, như
test. Tất định: id nháp / id nguồn / dấu thời gian sinh từ seed cố định (--seed), chạy lại cho cùng nội dung (trừ băm mật
khẩu, có muối ngẫu nhiên). KHÔNG BAO GIỜ ghi vào mcp/data/ hay mcp/drafts/ (từ chối nếu --out trỏ vào đó).
Mật khẩu mẫu: nha_mau / matkhau-mau-1, xem_mau / matkhau-xem-1. Token MCP mẫu: xem env.sh (chuỗi giả).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parents[1]
FORBIDDEN = [MCP_DIR / "data", MCP_DIR / "drafts"]

ADMIN, ADMIN_PW = "nha_mau", "matkhau-mau-1"
VIEWER, VIEWER_PW = "xem_mau", "matkhau-xem-1"
FULL_TOKEN = "f0" * 20          # token giả, chỉ dùng với bộ mẫu
READ_TOKEN = "r0" * 20
VI_MAU_TOKEN = "v0" * 20        # token giả của MCP Ví giả (scripts/vi_mcp_mau.py)
VI_MAU_PORT = 8792

# Người bịa: khoá → (họ tên, ngày sinh, giới tính)
PEOPLE = {
    "bo": ("Nguyễn Văn An", "1988-03-15", "male"),
    "me": ("Trần Thị Bình", "1990-07-22", "female"),
    "con": ("Nguyễn Gia Cát", "2024-05-10", "male"),
    "ba": ("Lê Thị Dung", "1958-11-03", "female"),
}
FACILITY_A = "Phòng khám Đa khoa Mẫu A"
FACILITY_B = "Bệnh viện Mẫu B"
VAX_CENTER = "Trung tâm Tiêm chủng Mẫu C"


def _check_out(out: Path) -> Path:
    out = out.expanduser().resolve()
    for bad in FORBIDDEN:
        if out == bad.resolve() or bad.resolve() in out.parents:
            raise SystemExit(f"Từ chối: {out} nằm trong {bad} (dữ liệu thật). Chọn thư mục tạm khác.")
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"Từ chối: {out} đã có file — chọn thư mục rỗng / chưa có.")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    return out


def _prepare_env(out: Path) -> None:
    """Đặt biến môi trường TRƯỚC khi import app (ledger.DB_PATH, importer.DRAFT_DIR đọc lúc import)."""
    os.environ["LEDGER_DB"] = str(out / "family.db")
    os.environ["IMPORT_DRAFT_DIR"] = str(out / "drafts")
    os.environ["HF_DB_KEY"] = ""            # SQLite thường như test (DB thật dùng SQLCipher)
    os.environ.pop("FINWEALTH_OWNER", None)
    os.environ["MCP_OWNER"] = ADMIN
    sys.path.insert(0, str(MCP_DIR))


def _determinism(seed: int) -> None:
    """id nháp (secrets.token_hex), id nguồn (uuid4), dấu thời gian ghi sổ (now_iso) theo seed cố định."""
    import secrets
    from datetime import datetime, timedelta, timezone

    rng = random.Random(seed)
    secrets.token_hex = lambda n=32: rng.getrandbits(8 * n).to_bytes(n, "big").hex()
    uuid.uuid4 = lambda: uuid.UUID(int=rng.getrandbits(128), version=4)
    clock = {"t": datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)}

    def now_iso() -> str:
        clock["t"] += timedelta(seconds=1)
        return clock["t"].isoformat(timespec="seconds")

    from health_finwealth import dates
    original = dates.now_iso
    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "").startswith("health_finwealth") and getattr(mod, "now_iso", None) is original:
            mod.now_iso = now_iso


def _docs() -> list[tuple[str, dict]]:
    """(khoá người, phiếu theo lược đồ ExtractedDocument). Ngày trong 2026, hẹn tái khám / mũi sau sau 12/12/2026."""
    def patient(k):
        name, birth, gender = PEOPLE[k]
        return {"name": name, "birth_date": birth, "gender": gender}

    return [
        ("bo", {
            "document_kind": "xet_nghiem", "document_date": "10/05/2026", "facility": FACILITY_A,   # ngày kiểu VN → tidy
            "patient": patient("bo"),
            "lab_results": [
                {"name": "Glucose", "value": "6,2", "unit": "mmol/L", "reference_range": "3,9 - 6,4", "loinc": "2345-7",
                 "group": "Sinh hoá"},
                {"name": "Cholesterol toàn phần", "value": "5.9 H", "unit": "mmol/L", "reference_range": "< 5.2",
                 "group": "Sinh hoá"},
            ]}),
        ("bo", {
            "document_kind": "xet_nghiem", "document_date": "2026-11-20", "facility": FACILITY_A,
            "doctor": "BS. Phạm Văn Mẫu", "patient": patient("bo"),
            "lab_results": [
                {"name": "Glucose", "value": "7,1", "unit": "mmol/L", "reference_range": "3,9 - 6,4", "flag": "cao",
                 "loinc": "2345-7", "group": "Sinh hoá", "method_or_note": "lúc đói"},
                {"name": "HbA1c", "value": "6.8", "unit": "%", "reference_range": "4 - 6", "flag": "cao",
                 "group": "Sinh hoá"},
                {"name": "Cholesterol toàn phần", "value": "5,4", "unit": "mmol/L", "reference_range": "< 5.2",
                 "group": "Sinh hoá"},
                {"name": "WBC", "value": "7.2", "unit": "G/L", "reference_range": "4 - 10", "group": "Huyết học"},
            ]}),
        ("bo", {
            "document_kind": "phieu_kham", "document_date": "2026-11-20", "facility": FACILITY_A,
            "department": "Khám Nội", "doctor": "BS. Phạm Văn Mẫu", "visit_kind": "ngoai_tru",
            "reason": "Khám định kỳ huyết áp", "symptoms": "Đôi khi nhức đầu buổi sáng",
            "patient": patient("bo"),
            "diagnoses": [{"name": "Tăng huyết áp vô căn", "icd10": "I10", "is_primary": True, "is_chronic": True},
                          {"name": "Rối loạn dung nạp glucose", "icd10": "R73"}],
            "vital_signs": [{"kind": "huyet_ap", "value": "145/92", "unit": "mmHg"},
                            {"kind": "mach", "value": "78", "unit": "lần/phút"},
                            {"kind": "can_nang", "value": "72", "unit": "kg"}],
            "medications": [
                {"name": "Amlodipin 5mg", "dosage": "Uống 1 viên x 1 lần/ngày buổi sáng", "quantity": "30 viên",
                 "duration_days": 30},
                {"name": "Metformin 500mg", "dosage": "Uống 1 viên x 2 lần/ngày sau ăn sáng, tối", "quantity": "60 viên",
                 "duration_days": 30}],
            "conclusion": "Theo dõi huyết áp tại nhà, giảm muối.", "follow_up_date": "20/12/2026",
            "billing": {"invoice_number": "HD-MAU-0001", "invoice_date": "2026-11-20", "total_amount": "850.000",
                        "patient_paid": "850.000", "lines": [{"description": "Khám bệnh", "amount": "300.000"},
                                                             {"description": "Xét nghiệm", "amount": "550.000"}]}}),
        ("me", {
            "document_kind": "xet_nghiem", "document_date": "2026-09-05", "facility": FACILITY_B,
            "patient": patient("me"),
            "lab_results": [
                {"name": "TSH", "value": "2.1", "unit": "mIU/L", "reference_range": "0.27 - 4.2", "loinc": "3016-3"},
                {"name": "Ferritin", "value": "12 L", "unit": "ng/mL", "reference_range": "13 - 150"},
                {"name": "Hemoglobin", "value": "118", "unit": "g/L", "reference_range": "120 - 150", "flag": "thap"},
            ]}),
        ("me", {
            "document_kind": "don_thuoc", "document_date": "2026-12-01", "facility": FACILITY_B,
            "doctor": "BS. Hoàng Thị Mẫu", "patient": patient("me"),
            "diagnoses": [{"name": "Thiếu máu thiếu sắt", "icd10": "D50"}],
            "medications": [
                {"name": "Sắt fumarat 200mg", "dosage": "Uống 1 viên x 1 lần/ngày sau ăn trưa", "quantity": "30 viên",
                 "duration_days": 30},
                {"name": "Vitamin D3 1000IU", "dosage": "Uống 1 viên buổi sáng", "duration_days": 14}],
            "follow_up_date": "2026-12-29"}),
        ("con", {
            "document_kind": "tiem_chung", "facility": VAX_CENTER, "patient": patient("con"),
            "immunizations": [
                {"vaccine": "Vaxigrip Tetra", "disease": "Cúm", "date": "10/08/2026", "dose": "Mũi 1",
                 "dose_ml": "0,25 ml", "lot": "LOT-MAU-01", "route_site": "TB/đùi trái", "next_due": "2026-12-26"},
                {"vaccine": "MMR II", "disease": "Sởi – Quai bị – Rubella", "date": "2026-08-10", "dose": "Mũi 1",
                 "lot": "LOT-MAU-02"}]}),
        ("con", {
            "document_kind": "kham_suc_khoe", "document_date": "2026-10-15", "facility": FACILITY_A,
            "patient": patient("con"),
            "vital_signs": [{"kind": "can_nang", "value": "11,2", "unit": "kg"},
                            {"kind": "chieu_cao", "value": "84", "unit": "cm"},
                            {"kind": "nhiet_do", "value": "36,8", "unit": "°C"}],
            "conclusion": "Phát triển bình thường.",
            "billing": {"invoice_number": "HD-MAU-0002", "total_amount": "200.000", "patient_paid": "200.000"}}),
        ("ba", {
            "document_kind": "giay_ra_vien", "document_date": "2026-06-05", "facility": FACILITY_B,
            "visit_kind": "noi_tru", "reason": "Viêm phổi", "patient": patient("ba"),
            "diagnoses": [{"name": "Viêm phổi do vi khuẩn", "icd10": "J15", "is_primary": True},
                          {"name": "Đái tháo đường type 2", "icd10": "E11", "is_chronic": True}],
            "imaging_or_procedures": [{"name": "X-quang ngực thẳng", "conclusion": "Đám mờ đáy phổi phải"}],
            "conclusion": "Ra viện, tái khám sau 2 tuần.", "follow_up_date": "2026-06-19",
            "billing": {"invoice_number": "HD-MAU-0003", "invoice_date": "2026-06-05", "total_amount": "4.500.000",
                        "insurance_paid": "3.600.000", "patient_paid": "900.000"}}),
    ]


def _coverages(conn, ledger) -> None:
    for i, (k, (name, birth, _)) in enumerate(PEOPLE.items(), start=1):
        ledger.upsert_coverage(conn, owner=ADMIN, member_name=name, birth_date=birth, kind="bhyt", insurer="BHXH Việt Nam",
                               card_number=f"GD4790000000{i:03d}", benefit_percent=80, primary_facility=FACILITY_B,
                               valid_from="2026-01-01", valid_to="2026-12-31")
    name, birth, _ = PEOPLE["bo"]
    ledger.upsert_coverage(conn, owner=ADMIN, member_name=name, birth_date=birth, kind="tu_nhan",
                           insurer="Bảo hiểm Mẫu Sức Khoẻ", card_number="TN-MAU-000123", annual_limit=20_000_000,
                           claim_deadline_days=60, valid_from="2026-01-01", valid_to="2026-12-31",
                           note="Hợp đồng mẫu, ngoại trú 80%")
    name, birth, _ = PEOPLE["ba"]
    ledger.upsert_coverage(conn, owner=ADMIN, member_name=name, birth_date=birth, kind="tu_nhan",
                           insurer="Bảo hiểm Mẫu Hưu Trí", annual_limit=50_000_000, claim_deadline_days=30,
                           valid_from="2026-01-01", valid_to="2026-12-31")


VI_EXPORT_SQL = {  # cùng câu SQL Ví dùng trong WalletUIClone/db.js healthExport() (như tests/fake_wallet.py)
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


def _vi_export(path: Path) -> None:
    """Dựng bảng Ví giả trong bộ nhớ rồi ghi đúng định dạng get_health_insurance_data ra vi-mau.json."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _finwealth_tables(conn)
    data = {key: [dict(r) for r in conn.execute(sql)] for key, sql in VI_EXPORT_SQL.items()}
    data["claim_nos"] = [r[0] for r in conn.execute("SELECT claim_no FROM insurance_claims WHERE claim_no <> ''")]
    data["social_config"] = HEALTH_CONFIG["socialInsurance"]
    conn.close()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _finwealth_tables(conn: sqlite3.Connection) -> None:
    """Bảng/cột Ví giả tối thiểu (đủ cho healthExport) — như tests/test_finwealth_costs.py và tests/test_insurance_terms.py."""
    conn.executescript("""
    CREATE TABLE insurance_contracts (id INTEGER PRIMARY KEY, profile_id TEXT, kind TEXT, name TEXT, insurer TEXT,
      policy_no TEXT, policyholder TEXT, insured TEXT, insured_birth TEXT, beneficiary TEXT, start_date TEXT, end_date TEXT,
      status TEXT, sum_assured REAL, benefits TEXT, notes TEXT, premium_amount REAL DEFAULT 0, premium_period TEXT DEFAULT
      'year', mandatory_years REAL);
    CREATE TABLE insurance_claims (id INTEGER PRIMARY KEY, contract_id INTEGER, claim_no TEXT, treatment_date TEXT,
      end_date TEXT, approved_date TEXT, facility TEXT, diagnosis TEXT, claimed REAL, approved REAL, status TEXT, note TEXT,
      source TEXT, created_at TEXT, updated_at TEXT);
    CREATE TABLE insurance_values (id INTEGER PRIMARY KEY, contract_id INTEGER, as_of TEXT, value REAL);
    CREATE TABLE insurance_benefits (id INTEGER PRIMARY KEY, contract_id INTEGER, product TEXT, insured TEXT,
      insured_birth TEXT, category TEXT, name TEXT, amount REAL, basis TEXT, conditions TEXT, waiting_days INTEGER,
      end_date TEXT, max_count INTEGER, used_count INTEGER DEFAULT 0, child_adjust INTEGER DEFAULT 0, headline INTEGER
      DEFAULT 0, sort INTEGER DEFAULT 0, notes TEXT, limit_type TEXT, pool_id INTEGER);
    CREATE TABLE insurance_claim_lines (id INTEGER PRIMARY KEY, claim_id INTEGER, benefit_id INTEGER, amount REAL,
      days INTEGER);
    CREATE TABLE social_people (profile_id TEXT, birth TEXT, sex TEXT);
    CREATE TABLE social_salaries (profile_id TEXT, from_month TEXT, salary REAL);
    """)
    bo, me = PEOPLE["bo"], PEOPLE["me"]
    conn.executemany("INSERT INTO insurance_contracts (id, profile_id, kind, name, insurer, policy_no, policyholder, insured, "
                     "insured_birth, beneficiary, start_date, end_date, status, sum_assured, notes, premium_amount) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
                         (1, "p1", "health", "Sức khoẻ mẫu của bố", "Bảo hiểm Mẫu Sức Khoẻ", "POL-MAU-0001", me[0], bo[0],
                          bo[1], me[0], "2026-01-01", "2026-12-31", "active", 0, "Hợp đồng POL-MAU-0001", 6_000_000),
                         (2, "p1", "life", "Nhân thọ mẫu của mẹ", "Nhân Thọ Mẫu", "POL-MAU-0002", me[0], me[0], me[1],
                          bo[0], "2024-03-01", None, "active", 500_000_000, None, 12_000_000)])
    conn.executemany("INSERT INTO insurance_claims (id, contract_id, claim_no, treatment_date, facility, diagnosis, claimed, "
                     "approved, status, note) VALUES (?,?,?,?,?,?,?,?,?,?)", [
                         (1, 1, "HS-MAU-01", "2026-03-10", FACILITY_A, "Viêm họng", 600_000, 480_000, "partial",
                          "đồng chi trả 20%"),
                         (2, 1, None, "2026-11-20", FACILITY_A, "Tăng huyết áp", 850_000, 0, "pending", None)])
    conn.executemany("INSERT INTO insurance_values (contract_id, as_of, value) VALUES (?,?,?)",
                     [(2, "2025-03-01", 8_000_000), (2, "2026-03-01", 20_000_000)])
    conn.executemany("INSERT INTO insurance_benefits (id, contract_id, category, name, amount, limit_type, pool_id, "
                     "waiting_days) VALUES (?,?,?,?,?,?,?,?)", [
                         (1, 1, "medical", "Hạn mức ngoại trú", 20_000_000, "year", None, None),
                         (2, 1, "medical", "Nằm viện", 10_000_000, "year", None, 30),
                         (3, 2, "critical", "Bệnh hiểm nghèo", 200_000_000, None, None, 90),
                         (4, 2, "death", "Tử vong", 500_000_000, None, None, None)])
    conn.execute("INSERT INTO insurance_claim_lines VALUES (1, 1, 1, 480000, NULL)")
    conn.executemany("INSERT INTO social_people VALUES (?,?,?)", [("p1", bo[1], "male"), ("p2", "1970-01-01", "female")])
    conn.executemany("INSERT INTO social_salaries VALUES (?,?,?)",
                     [("p1", "2012-01", 8_000_000), ("p1", "2020-01", 20_000_000), ("p1", "2025-07", 30_000_000)])
    conn.execute("PRAGMA journal_mode=WAL")
    conn.commit()


HEALTH_CONFIG = {"socialInsurance": {   # tham số giả (cùng dạng health-config.json của Finwealth), không phải số luật
    "checkedAt": "2026-11-01", "retirementAge": {"male": 62, "female": 60}, "minYears": 15, "pensionStartsNextMonth": True,
    "maxRate": 0.75, "roadmapCompleteBirth": {"male": "1966-10", "female": "1975-05"},
    "pensionRate": {"male": {"points": [[15, 0.40], [20, 0.45]], "perYearAfter": 0.02},
                    "female": {"points": [[15, 0.45]], "perYearAfter": 0.02}},
    "rates": {"employee": [{"key": "pension", "label": "BHXH", "rate": 0.08}, {"key": "health", "label": "BHYT", "rate": 0.015},
                           {"key": "unemployment", "label": "BHTN", "rate": 0.01}],
              "employer": [{"key": "social", "label": "BHXH", "rate": 0.175}, {"key": "health", "label": "BHYT", "rate": 0.03}]},
    "luongCoSo": [["2024-07", 2_340_000]], "capTimes": 20,
    "adjustFactors": {"2012": 1.6, "2020": 1.15, "2025": 1.0}, "adjustNote": "Hệ số mẫu", "sources": []}}


async def _seed(out: Path) -> dict:
    from health_finwealth import ledger, nutrition
    from health_finwealth.records import HealthRecords
    from health_finwealth.store import users
    from health_finwealth.store.local import LocalStore
    from health_finwealth.vn_import import importer
    from health_finwealth.vn_import.schema import ExtractedDocument
    from health_finwealth.web import reminders

    assert ledger.DB_PATH == out / "family.db" and importer.DRAFT_DIR == out / "drafts"
    with ledger.connect() as conn:
        users.create(conn, ADMIN, ADMIN_PW, role="admin", full_name="Chủ hộ mẫu", email="nha_mau@example.com")
        users.create(conn, VIEWER, VIEWER_PW, full_name="Người xem mẫu", email="xem_mau@example.com")
        _coverages(conn, ledger)

    store = LocalStore(ADMIN)
    records = HealthRecords(store)
    committed = []
    for key, raw in _docs():
        doc = ExtractedDocument.model_validate(raw)
        name, birth, gender = PEOPLE[key]
        member = await importer.resolve_target_member(records, None, {"name": name, "birth_date": birth, "gender": gender})
        draft = importer.create_draft(doc, member, [], "mau", owner=ADMIN)
        committed.append(await importer.commit(store, draft["id"], owner=ADMIN))

    members = {m["name"]: m for m in await records.members()}
    ids = {k: members[v[0]]["id"] for k, v in PEOPLE.items()}

    with ledger.connect() as conn:
        # lịch nhắc thuốc từ đơn trong kho (như trang /nhac-thuoc/tao)
        rx = await store.query_all("MedicationRequest")
        for r in rx:
            res = r["resource_raw"]
            med = (res.get("medicationCodeableConcept") or {}).get("text") or ""
            subject = next(m for m in members.values() if r["source_id"] in m["source_ids"])
            times = {"Amlodipin 5mg": ["07:00"], "Metformin 500mg": ["07:30", "19:30"],
                     "Sắt fumarat 200mg": ["12:30"], "Vitamin D3 1000IU": ["07:00"]}.get(med)
            if not times:
                continue
            start = (res.get("authoredOn") or "")[:10]
            days = 14 if "Vitamin D3" in med else 30
            from datetime import date, timedelta
            end = (date.fromisoformat(start) + timedelta(days=days - 1)).isoformat()
            reminders.create(conn, owner=ADMIN, member=subject, med_name=med, times=times, start=start, end=end,
                             dosage=((res.get("dosageInstruction") or [{}])[0]).get("text"), visit_date=start,
                             source_ref=f"{r['source_id']}/{r['source_resource_id']}")
        rid = conn.execute("SELECT id FROM med_reminder WHERE med_name='Amlodipin 5mg'").fetchone()[0]
        reminders.set_taken(conn, rid, ADMIN, "2026-11-21", "07:00", True)
        reminders.set_taken(conn, rid, ADMIN, "2026-11-22", "07:00", True)

        # hồ sơ bồi thường: một hồ sơ chuyển sang "đã nộp"
        bo_claim = conn.execute("SELECT id FROM claim WHERE member_name=?", (PEOPLE["bo"][0],)).fetchone()
        if bo_claim:
            ledger.update_claim(conn, bo_claim[0], owner=ADMIN, status="da_nop", claim_number="BT-MAU-7788",
                                note="Nộp qua app bảo hiểm mẫu", on="2026-11-25")

        # dinh dưỡng của con (2 thời kỳ)
        for since, form in [
            ("2026-06-01", {"milk_name_0": "Sữa công thức mẫu", "milk_kind_0": "cong_thuc", "milk_ml_0": "180",
                            "milk_times_0": "4", "main_meals": "2", "snacks": "1", "food_tinh_bot": "cháo"}),
            ("2026-10-20", {"milk_name_0": "Sữa tươi mẫu", "milk_kind_0": "sua_tuoi", "milk_ml_0": "150", "milk_times_0": "3",
                            "main_meals": "3", "snacks": "2", "added_fat": "co", "food_tinh_bot": "cơm nát, cháo",
                            "food_thit_do": "thịt heo băm", "food_ca": "cá hồi", "food_rau_cu": "bí đỏ, cà rốt",
                            "food_trai_cay": "chuối", "dislikes": "rau đắng"}),
        ]:
            form = {**form, "since": since}
            day, data = nutrition.from_form(form)
            nutrition.save(conn, ADMIN, ids["con"], day, data)

        users.set_access(conn, VIEWER, ADMIN, [ids["me"], ids["con"]])
    await store.aclose()

    counts = {}
    with ledger.connect() as conn:
        for t in ("app_user", "fhir_source", "fhir_resource", "document", "invoice", "coverage", "claim", "claim_event",
                  "med_reminder", "med_dose", "nutrition_plan"):
            counts[t] = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    return {"members": ids, "committed": len(committed), "counts": counts}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Tạo bộ dữ liệu mẫu (bịa) cho Health Finwealth.")
    ap.add_argument("--out", help="thư mục đích (rỗng / chưa có); mặc định thư mục tạm mới")
    ap.add_argument("--seed", type=int, default=20261201, help="seed cố định cho id / dấu thời gian")
    args = ap.parse_args(argv)
    out = _check_out(Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="hf-mau-")))
    _prepare_env(out)
    import health_finwealth.vn_import.importer  # noqa: F401  (nạp module trước khi vá now_iso)
    import health_finwealth.web.reminders  # noqa: F401
    import health_finwealth.nutrition  # noqa: F401
    _determinism(args.seed)
    _vi_export(out / "vi-mau.json")
    info = asyncio.run(_seed(out))
    env_lines = [f"LEDGER_DB={out / 'family.db'}", f"IMPORT_DRAFT_DIR={out / 'drafts'}",
                 f"FINWEALTH_MCP_URL=http://127.0.0.1:{VI_MAU_PORT}/mcp", f"FINWEALTH_MCP_TOKEN={VI_MAU_TOKEN}",
                 "HF_DB_KEY=", f"MCP_OWNER={ADMIN}", f"MCP_AUTH_TOKEN={FULL_TOKEN}", f"MCP_READ_TOKEN={READ_TOKEN}",
                 "MCP_HOST=127.0.0.1", "MCP_PORT=8799", "MCP_PRIVACY_MODE=strict"]
    (out / "env.sh").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), **info}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
